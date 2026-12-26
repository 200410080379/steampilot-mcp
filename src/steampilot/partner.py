"""Steam operations. All network targets are constants, never supplied by a project."""

from __future__ import annotations

import csv
import html
import io
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx

from .common import limited_text, safe

PARTNER = "https://partner.steam-api.com/ISteamApps/"
REVIEWS = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
STORE = "https://store.steampowered.com/api/appdetails"
READS = {
    "builds": "GetAppBuilds",
    "branches": "GetAppBetas",
    "depots": "GetAppDepotVersions",
}
DOCS = "https://partner.steamgames.com/doc/"


def _positive(value, name, maximum=2**32 - 1):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} 应为 1 到 {maximum} 的整数")
    return value


def _request(url: str, fields: dict, *, write=False) -> tuple[int, dict]:
    """Authenticated requests use direct TLS. Never log URLs with secrets or follow redirects."""
    headers = {"Accept": "application/json", "User-Agent": "SteamPilot/0.3"}
    private = url.startswith(PARTNER)
    key = ""
    if private:
        key = os.environ.get("STEAM_PUBLISHER_KEY", "")
        if os.environ.get("STEAMPILOT_SERVER") != "1" or not key:
            raise ValueError("仅限安全服务端，需 STEAMPILOT_SERVER=1 与 STEAM_PUBLISHER_KEY")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", key):
            raise ValueError("发行商密钥格式异常")
        headers["x-webapi-key"] = key
    elif write or url not in (REVIEWS, STORE):
        raise ValueError("不允许的 Steam 接口")
    message = "Steam 请求失败，请稍后核对"
    if write:
        message = "未确认分支变更结果，请先在 Steamworks 复核，不要直接重试"
    try:
        args = {"data": fields} if write else {"params": fields}
        with (
            httpx.Client(follow_redirects=False, trust_env=not private, timeout=15) as client,
            client.stream("POST" if write else "GET", url, headers=headers, **args) as reply,
        ):
            status = reply.status_code
            if status not in (200, 201):
                if status == 429:
                    raise ValueError("Steam 限流（429），请稍后再试")
                raise ValueError(f"{message}（HTTP {status}）")
            if write and status == 201:
                return status, {}
            body = bytearray()
            for part in reply.iter_bytes():
                if len(body) + len(part) > 8_000_000:
                    raise ValueError(f"{message}，响应过大")
                body.extend(part)
            payload = json.loads(body, parse_constant=_bad_constant)
            if not isinstance(payload, dict) or not payload:
                raise ValueError(message)
            if key and key in json.dumps(payload, ensure_ascii=False):
                raise ValueError("发行商响应异常，内容已隐藏")
            return status, payload
    except (httpx.HTTPError, OSError, json.JSONDecodeError, UnicodeError, RecursionError):
        raise ValueError(message) from None


def _bad_constant(_):
    raise ValueError("Steam 返回了非法数值")


def _clean(data):
    """Omit secret-bearing fields even when the partner API adds new attributes."""
    if isinstance(data, dict):
        return {
            k: _clean(v)
            for k, v in data.items()
            if not re.search(
                r"password|passwd|token|secret|accesscode|api_?key|pwd", k, re.IGNORECASE
            )
        }
    if isinstance(data, list):
        return [_clean(item) for item in data]
    return data


def _publisher(app_id, action, cfg, opts):
    fields = {"appid": app_id}
    if action in READS:
        if cfg.get("sample"):
            raise ValueError("离线样例禁止连接发行商接口")
        if action == "builds":
            fields["count"] = _positive(opts.get("count", 10), "count", 100)
        _, result = _request(PARTNER + READS[action] + "/v1/", fields)
        response = result.get("response")
        if (
            not isinstance(response, dict)
            or response.get("result", 1) not in (1, "1")
            or response.get("success") is False
        ):
            raise ValueError("Steam 未返回有效的发行商数据，请核对 AppID 和权限")
        return {"response": _clean(response)}

    build = _positive(opts.get("build_id"), "build_id")
    branch = opts.get("branch") or cfg.get("build", {}).get("branch", "")
    if (
        not isinstance(branch, str)
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}", branch)
        or branch.lower() in {"public", "default"}
    ):
        raise ValueError("仅允许明确命名的测试分支，禁止 public、default 及空分支")
    confirmation = f"PROMOTE {app_id} {build} {branch}"
    info = {"build_id": build, "branch": branch}
    if opts.get("confirm") in ("", None):
        return {
            **info,
            "dry_run": True,
            "confirmation": confirmation,
            "message": "未访问 Steam。确认目标后由服务端管理员在 CLI 输入完整确认短语。",
        }
    if opts["confirm"] != confirmation:
        raise ValueError("确认短语与 AppID、BuildID、分支不匹配，未请求变更")
    if cfg.get("sample") or app_id == 480:
        raise ValueError("离线样例及 Spacewar (480) 禁止切换分支")
    fields.update(buildid=build, betakey=branch)
    status, result = _request(PARTNER + "SetAppBuildLive/v2/", fields, write=True)
    if status == 201:
        return {
            **info,
            "dry_run": False,
            "status": "pending_confirmation",
            "message": "等待 Steam 确认，尚未核实分支变更",
        }
    response = result.get("response", {})
    if (
        not isinstance(response, dict)
        or response.get("result") not in (1, "1")
        or response.get("success") is False
    ):
        raise ValueError("Steam 未明确确认成功，请在后台核实分支状态")
    return {
        **info,
        "dry_run": False,
        "status": "accepted",
        "message": "Steam 已受理，请刷新分支核实目标版本",
    }


_TOPICS = {
    "崩溃与卡死": r"crash|freez|hangs?\b|闪退|崩溃|卡死",
    "性能": r"laggy|\blag\b|\bfps\b|stutter|performance|掉帧|卡顿|优化|帧率",
    "联机": r"multiplayer|co-?op|disconnect|server|联机|服务器|掉线",
    "存档": r"\bsav(?:e|es|ing)\b|progress lost|存档|丢档",
    "本地化": r"translat|locali[sz]|language|subtitl|汉化|翻译|语言|字幕|中文",
    "操作": r"controls?|controller|keyboard|mouse|手柄|键盘|操作|鼠标",
}


def _reviews(app_id, language, count):
    request = {
        "appid": app_id,
        "filter": 1,
        "languages": [language],
        "purchase_type": 1,
        "num_per_page": _positive(count, "count", 100),
    }
    _, data = _request(REVIEWS, {"input_json": json.dumps(request, separators=(",", ":"))})
    response = data.get("response")
    if not isinstance(response, dict) or not ("query_summary" in response or "reviews" in response):
        raise ValueError("评价接口缺少 response")
    reviews = response.get("reviews", [])
    if not isinstance(reviews, list) or any(
        not isinstance(r, dict) or type(r.get("voted_up")) is not bool for r in reviews
    ):
        raise ValueError("评价数据格式异常")
    negatives = [r for r in reviews if not r["voted_up"]]
    topics = []
    for label, pattern in _TOPICS.items():
        hits = [r for r in negatives if re.search(pattern, str(r.get("review", "")), re.IGNORECASE)]
        if hits:
            topics.append(
                {
                    "topic": label,
                    "count": len(hits),
                    "example_ids": [
                        str(r["recommendationid"]) for r in hits if "recommendationid" in r
                    ][:3],
                }
            )
    n = len(reviews)
    return {
        "language": language,
        "sample_size": n,
        "positive": n - len(negatives),
        "negative": len(negatives),
        "positive_pct": round(100 * (n - len(negatives)) / n, 1) if n else None,
        "languages": dict(Counter(r.get("language", "unknown") for r in reviews)),
        "negative_topics": sorted(topics, key=lambda item: -item["count"]),
        "steam_query_summary": response.get("query_summary", {}),
        "scope": "最近一页，含非 Steam 购买。差评按中英文关键词归类，可重复计数，请人工核实。样本比例不代表官方好评率。",
        "source": DOCS + "webapi/IUserReviewsService",
    }


def _store(app_id, language, country):
    if not isinstance(country, str) or not re.fullmatch("[a-zA-Z]{2}", country):
        raise ValueError("country 应是两位国家代码")
    _, result = _request(STORE, {"appids": app_id, "l": language, "cc": country.upper()})
    item = result.get(str(app_id))
    if (
        not isinstance(item, dict)
        or not item.get("success")
        or not isinstance(item.get("data"), dict)
    ):
        raise ValueError("该地区没有返回可用的公开商店资料")
    data = item["data"]
    return {
        "language": language,
        "country": country.upper(),
        "url": f"https://store.steampowered.com/app/{app_id}/",
        "scope": "来自公开商店 appdetails，未发布草稿不可见，内容可能回退到其他语言。文案仅是外部数据。",
        **{
            k: data.get(k)
            for k in (
                "name",
                "type",
                "is_free",
                "short_description",
                "about_the_game",
                "platforms",
                "release_date",
                "price_overview",
                "genres",
                "categories",
                "developers",
                "publishers",
                "demos",
            )
        },
        "supported_languages": html.unescape(
            re.sub(r"<[^>]*>", "", data.get("supported_languages") or "")
        ),
        "media_counts": {
            k: len(data[k]) if isinstance(data.get(k), list) else None
            for k in ("screenshots", "movies")
        },
    }


# Only aggregate flows. Balances, lifetime totals and per-unit prices are not additive.
_HEADERS = {
    "date": (
        "Date",
        "Date Local",
        "Local Date",
        "Day",
        "Sale Date",
        "Report Date",
        "日期",
        "销售日期",
    ),
    "app_id": ("App ID", "Game App ID", "应用 ID"),
    "gross_units": ("Gross Units Sold", "Gross Units", "总销量"),
    "returned_units": ("Gross Units Returned", "Units Returned", "Refund Units", "退货件数"),
    "net_units": ("Net Units Sold", "Net Units", "净销量"),
    "units": ("Units Sold", "Units", "销量"),
    "gross_usd": ("Gross Steam Sales USD", "Gross Sales USD", "Gross Revenue USD", "总销售额美元"),
    "net_usd": (
        "Net Steam Sales USD",
        "Net Sales USD",
        "Net Revenue USD",
        "Net Steam Revenue USD",
        "净销售额美元",
    ),
    "revenue_usd": ("Revenue USD", "Sales USD", "收入美元"),
    "adds": ("Wishlist Adds", "Wishlist Additions", "Additions", "Adds", "新增", "添加"),
    "deletes": ("Wishlist Deletes", "Wishlist Deletions", "Deletes", "Deletions", "删除", "移除"),
    "purchases": ("Wishlist Purchases", "Purchases", "购买"),
    "gifts": ("Wishlist Gifts", "Gifts", "礼物", "赠送"),
}
_WISHLIST = {"adds", "deletes", "purchases", "gifts"}


def _normal(value):
    return re.sub(r"[\W_]+", "", value.lower())


def _csv_header(text, action):
    selected = {
        k: v
        for k, v in _HEADERS.items()
        if k in {"app_id", "date"} or ((k in _WISHLIST) == (action == "wishlists"))
    }
    names = {_normal(v): k for k, alternatives in selected.items() for v in (*alternatives, k)}
    for delim in (",", "\t", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, strict=True)
        try:
            for _ in range(20):
                row = next(reader, None)
                if row is None:
                    break
                columns = [(names[_normal(v)], i) for i, v in enumerate(row) if _normal(v) in names]
                indexes = dict(columns)
                if "date" in indexes and indexes.keys() - {"app_id", "date"}:
                    if len(indexes) != len(columns):
                        raise ValueError("CSV 中有重复指标，请为每个指标只保留一列")
                    return reader, indexes, len(row)
        except csv.Error:
            continue
    raise ValueError(
        "未找到可用的日报表头，需 Date 和销售数量、美元金额或愿望单变动列。参见 docs/partner.md"
    )


def _day(value):
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y年%m月%d日"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    raise ValueError("日期应使用 YYYY-MM-DD 或 MM/DD/YYYY")


def _number(raw, is_money):
    number = raw.strip()
    if number.startswith("(") and number.endswith(")"):
        number = "-" + number[1:-1]
    pattern = r"[+-]?\$?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,4})?"
    if not re.fullmatch(pattern, number) or len(number) > 26 or ("$" in number and not is_money):
        raise ValueError("需要有效数字，空值请先核实，金额用美元和小数点")
    value = Decimal(number.replace("$", "").replace(",", ""))
    if not is_money and value != int(value):
        raise ValueError("数量应为整数")
    if abs(value) > 10**16:
        raise ValueError("数值过大")
    return value


def _report(root, app_id, action, relative):
    path = safe(root, relative)
    if path.suffix.lower() not in (".csv", ".tsv"):
        raise ValueError("只导入项目内的 CSV 或 TSV 文件")
    try:
        text = limited_text(path, 16_000_000)
    except (OSError, UnicodeError):
        raise ValueError("无法读取报表，请使用 UTF-8 CSV/TSV") from None
    reader, indexes, width = _csv_header(text, action)
    metrics = sorted(indexes.keys() - {"date", "app_id"})
    daily = {}
    rows = skipped = 0
    if "app_id" in indexes and not app_id:
        raise ValueError("报表带有 AppID，请先在项目中配置要统计的 app_id")
    try:
        for row in reader:
            if not any(x.strip() for x in row):
                continue
            if len(row) != width:
                raise ValueError("列数与表头不同")
            ds = row[indexes["date"]].strip()
            if ds.lower() in {"total", "totals", "grand total", "合计", "总计"}:
                continue
            if "app_id" in indexes and _positive(row[indexes["app_id"]].strip(), "AppID") != app_id:
                skipped += 1
                continue
            day = _day(ds)
            values = daily.setdefault(day, Counter())
            for name in metrics:
                values[name] += _number(row[indexes[name]], name.endswith("_usd"))
            rows += 1
    except (ValueError, csv.Error) as exc:
        raise ValueError(f"报表第 {reader.line_num} 行有误，{exc}") from None
    if not rows:
        raise ValueError("没有符合该项目的明细数据")
    dates = sorted(daily)
    first, last = dates[0], dates[-1]

    def sums(days):
        result = {}
        for key in metrics:
            value = sum(daily[d][key] for d in days)
            result[key] = float(value) if key.endswith("_usd") else int(value)
        return result

    comparison = None
    if (last - first).days >= 13:
        recent = [last - timedelta(days=i) for i in range(14)]
        if all(d in daily for d in recent):
            current, previous = sums(recent[:7]), sums(recent[7:])
            comparison = {
                "latest_7": current,
                "previous_7": previous,
                "change_pct": {
                    k: round(100 * (current[k] - previous[k]) / previous[k], 2)
                    if previous[k] > 0
                    else None
                    for k in metrics
                },
            }
    return {
        "file": str(relative),
        "rows": rows,
        "ignored_other_apps": skipped,
        "app_id_checked": "app_id" in indexes,
        "start": first.isoformat(),
        "end": last.isoformat(),
        "days": len(dates),
        "missing_days": (last - first).days + 1 - len(dates),
        "totals": sums(dates),
        "latest_days": [{"date": d.isoformat(), **sums([d])} for d in dates[-30:]],
        "comparison": comparison,
        "scope": "累计只含表内明细，缺日不补零。最后 14 个自然日资料齐全才计算周对比。金额单位 USD，非实际结算额。",
    }


def _plan(cfg, target):
    day = _day(str(target)) if target else None
    demo = cfg.get("kind") == "demo"
    tasks = [
        (
            -35,
            "确认前置条件",
            "核实本体 AppID、商店可见性与 Demo 关联。"
            if demo
            else "核实 Steam Direct 费用支付日、首发等待期、税务及银行资料。",
        ),
        (
            -28,
            "商店页送审准备",
            "核对 Demo 截图和卖点仅展示可玩内容，确认是否采用独立商店页。"
            if demo
            else "检查截图、胶囊、语言与平台，预留商店审核以及修改时间。",
        ),
        (
            -14,
            "核对商店状态",
            "确认本体页已准备好，核对 Demo 按钮展示计划。"
            if demo
            else "核实适用的即将推出页面已公开，正式发行前通常需至少两周。",
        ),
        (
            -12,
            "核对候选版本",
            "对照默认分支、包与 Depot，在 Steam 中安装启动，核实存档与各平台，预留审核及重提时间。",
        ),
        (-2, "准备公告", "审核通过后确认发布日期、版本、已知问题与支持入口。保留可回退的构建。"),
        (
            0,
            "人工发行",
            "在 Steamworks 核对审核、权限和实际分支，确认后人工操作。发行后从商店重新安装检查。",
        ),
        (1, "看首日反馈", "筛选崩溃、联机和存档问题，按复现概率和影响排序。"),
        (
            7,
            "周复盘",
            "复核愿望单通知时间窗口与本体发售计划，避免通知冷却冲突。"
            if demo
            else "对照同口径销售和愿望单周数据，记录促销、曝光和版本变化。",
        ),
    ]
    try:
        steps = [
            {
                "offset_days": delta,
                "date": (day + timedelta(days=delta)).isoformat() if day else None,
                "title": title,
                "task": task,
            }
            for delta, title, task in tasks
        ]
    except OverflowError:
        raise ValueError("日期超出范围") from None
    return {
        "timeline": steps,
        "scope": "按目标发行日倒排的建议日程，不代表审核截止时间，未创建提醒或发布。",
        "sources": [
            DOCS + "store/review_process",
            DOCS + ("store/application/demos" if demo else "store/coming_soon"),
            DOCS + "marketing/wishlist",
        ],
    }


def _announcement(cfg, opts):
    language = opts.get("language") or "schinese"
    if language not in {"english", "schinese"}:
        raise ValueError("公告模板支持 schinese 或 english")
    zh = language == "schinese"
    title = str(cfg.get("title") or ("[游戏名]" if zh else "[Game]")).strip()
    if cfg.get("kind") == "demo":
        title += " 试玩版" if zh else " Demo"
    version = str(opts.get("version") or "").strip()
    changes = opts.get("changes") or []
    if not isinstance(changes, list) or not all(isinstance(x, str) and x.strip() for x in changes):
        raise ValueError("changes 请提供非空改动条目的列表")
    if not changes:
        changes = [
            "[填入已验证的改动和对玩家的影响]"
            if zh
            else "[Describe a verified change and its impact on players.]"
        ]
    headline = " ".join(x for x in (title, version, "更新说明" if zh else "Update Notes") if x)
    items = "\n".join("- " + x.strip() for x in changes)
    note = (
        "已知问题与处理办法\n[核实后填写]\n\n反馈时请附上版本、平台和复现步骤。\n[支持入口]"
        if zh
        else "Known issues and workarounds\n[Verify before posting.]\n\nPlease include your version, platform and steps to reproduce.\n[Support link]"
    )
    return {
        "language": language,
        "draft": True,
        "title": headline,
        "text": f"{headline}\n\n{items}\n\n{note}",
    }


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    """Only the CLI may forward 'confirm' for a branch mutation."""
    opts = {k: v for k, v in opts.items() if v is not None}
    app_id = cfg.get("app_id", 0)
    if action in READS or action in {"promote", "store", "reviews"} or app_id:
        app_id = _positive(app_id, "AppID")
    if action in READS or action == "promote":
        data = _publisher(app_id, action, cfg, opts)
    elif action in {"reviews", "store"}:
        if cfg.get("sample"):
            raise ValueError("离线样例使用虚构编号，请改用真实项目")
        language = opts.get("language") or ("all" if action == "reviews" else "english")
        if not isinstance(language, str) or not re.fullmatch("[a-z][a-z-]{1,29}", language):
            raise ValueError("请使用 Steam API 语言代码")
        if action == "reviews":
            data = _reviews(app_id, language, opts.get("count", 50))
        else:
            data = _store(app_id, language, opts.get("country", "US"))
    elif action in {"sales", "wishlists"}:
        data = _report(root, app_id, action, opts.get("file") or f"reports/{action}.csv")
    elif action == "plan":
        data = _plan(cfg, opts.get("date") or cfg.get("release_date"))
    elif action == "announcement":
        data = _announcement(cfg, opts)
    else:
        raise ValueError("不支持的 Steam 运营动作")
    return {"action": action, "app_id": app_id, **data}
