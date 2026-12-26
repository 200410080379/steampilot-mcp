"""Compare public, region-specific Steam results with drafts or with other games.

Only the two public operations in partner.run are allowed here. Neither draft
content nor the rest of the user's configuration is passed to the data provider.
"""

from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from statistics import median

from . import partner

_PLATFORMS = {"windows": "windows", "macos": "mac", "linux": "linux"}
_SCOPE = (
    "公开商店快照只反映所选地区的可见内容，可能缓存或回退到其他语言。"
    "工具不读取后台草稿、包权益或审核进度。外部文案仅供比较。"
)
_CJK = re.compile(r"[\u3400-\u9fff]")


class _Visible(HTMLParser):
    """Read visible text without treating HTML as markup in the output UI."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag in {"br", "div", "p", "li", "hr", "h1", "h2", "h3"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1
        if tag in {"div", "p", "li", "h1", "h2", "h3"}:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _text(value):
    if not isinstance(value, str) or not value:
        return None
    parser = _Visible()
    try:
        parser.feed(value)
        parser.close()
    except (ValueError, AssertionError):
        return None
    plain = re.sub(
        r"\[/?(?:b|i|u|strike|h[123]|list|\*)\]", "", "".join(parser.parts), flags=re.IGNORECASE
    )
    return " ".join(plain.split()) or None


def _label(value, limit=240):
    text = _text(value)
    return text[:limit] if text else None


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _url(app_id, lang, country):
    return f"https://store.steampowered.com/app/{app_id}/?l={lang}&cc={country}"


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _platforms(public):
    raw = _as_dict(public.get("platforms"))
    return {
        name: raw[key] if type(raw.get(key)) is bool else None for name, key in _PLATFORMS.items()
    }


def _public(root, app_id, action, language, country):
    options = {"country": country} if action == "store" else {"count": 50}
    try:
        result = partner.run(root, {"app_id": app_id}, action, language=language, **options)
    except (ValueError, TypeError, OSError, RuntimeError, KeyError, AttributeError):
        return None
    if not isinstance(result, dict) or not result or result.get("ok") is False:
        return None
    if result.get("app_id", app_id) != app_id:
        return None
    if action == "store" and not any(
        result.get(k) is not None
        for k in (
            "name",
            "type",
            "demos",
            "platforms",
            "short_description",
            "media_counts",
            "about_the_game",
        )
    ):
        return None
    return result


def _excerpt(a, b):
    """Show the first mismatch even for very long descriptions."""
    if not isinstance(a, str) or not isinstance(b, str):
        return (a[:420] if isinstance(a, str) else a, b[:420] if isinstance(b, str) else b)
    start = 0
    if a != b:
        first = next(
            (i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]), min(len(a), len(b))
        )
        start = max(0, first - 100)

    def clip(value):
        return (
            ("…" if start else "")
            + value[start : start + 420]
            + ("…" if len(value) > start + 420 else "")
        )

    return clip(a), clip(b)


def _verify(root, cfg, language, country):
    draft = _as_dict(cfg.get("store"))
    linked_demo = cfg.get("kind") == "demo" and draft.get("separate_demo_page") is False
    app_id = cfg.get("app_id")
    target = cfg.get("base_app_id") if linked_demo else app_id
    if any(type(n) is not int or not 0 < n < 2**32 for n in (app_id, target)) or (
        linked_demo and target == app_id
    ):
        raise ValueError("请先核对 AppID，未设独立页面的 Demo 还需不同的本体 AppID")
    data = _public(root, target, "store", language, country)
    public = data or {}
    groups = {
        key: [] for key in ("differences", "unknown", "possible_fallback", "unfilled", "matching")
    }

    def field(name, expected, actual, *, fallback=False, note=""):
        if expected is None:
            group = "unfilled"
        elif actual is None:
            group = "unknown"
        elif expected == actual:
            group = "matching"
        elif fallback:
            group = "possible_fallback"
        else:
            group = "differences"
        a, b = _excerpt(expected, actual)
        entry = {"field": name, "expected": a, "actual": b}
        if note:
            entry["note"] = note
        groups[group].append(entry)

    if linked_demo:
        demos = public.get("demos")
        linked = None
        if isinstance(demos, list) and all(
            isinstance(d, dict) and _number(d.get("appid")) is not None for d in demos
        ):
            linked = any(d["appid"] == app_id for d in demos)
        field("base_app.demos", True, linked, note="只核对本体公开 Demo 列表中是否包含此 AppID。")
    else:
        field(
            "title",
            _text(cfg.get("title")),
            _text(public.get("name")),
            note="本地项目名称可能与本地化商品名不同。",
        )
        field("kind", cfg.get("kind"), _text(public.get("type")))
        for system, value in _platforms(public).items():
            expected = system in cfg["platforms"] if cfg.get("platforms") else None
            field("platforms." + system, expected, value)
        for key, external in (("screenshots", "screenshots"), ("trailers", "movies")):
            paths = draft.get(key)
            count = len(paths) if isinstance(paths, list) and paths else None
            actual = _number(_as_dict(public.get("media_counts")).get(external))
            field(f"store.{key}.count", count, actual, note="仅对照数量，不验证素材内容和排序。")
        texts = _as_dict(draft.get("texts"))
        for key, external in (("short", "short_description"), ("long", "about_the_game")):
            expected = _text(_as_dict(texts.get(language)).get(key))
            actual = _text(public.get(external))
            other = [
                lang
                for lang, local in texts.items()
                if lang != language and actual and _text(_as_dict(local).get(key)) == actual
            ]
            no_han = (
                language in {"schinese", "tchinese"}
                and _CJK.search(expected or "")
                and actual
                and not _CJK.search(actual)
                and re.search("[a-zA-Z]", actual)
            )
            note = ""
            if expected and actual and expected != actual:
                if other:
                    note = "与其他语言的本地文案相同，可能发生回退：" + ", ".join(other)
                elif no_han:
                    note = "中文草稿含汉字，公开文字只有非汉字字符，请人工切换语言复核。"
            if not actual:
                note = "接口没有提供可比较的正文，不能据此认定线上字段为空。"
            field(
                f"store.texts.{language}.{key}",
                expected,
                actual,
                fallback=bool(other or no_han),
                note=note,
            )
    status = "match"
    if data is None:
        status = "unavailable"
    elif groups["differences"]:
        status = "different"
    elif any(groups[k] for k in ("unknown", "possible_fallback", "unfilled")):
        status = "incomplete"
    return {
        "ok": data is not None,
        "status": status,
        "app_id": app_id,
        "public_app_id": target,
        "url": _url(target, language, country),
        "mode": "base_demo_link" if linked_demo else "store_page",
        **groups,
        "counts": {key: len(items) for key, items in groups.items()},
        "scope": _SCOPE
        + (" 未取得公开页面，请检查 AppID、地区、网络和页面可见性。" if data is None else ""),
    }


def _labels(raw):
    if not isinstance(raw, list):
        return None
    return [
        _label(_as_dict(item).get("description") if isinstance(item, dict) else item)
        for item in raw[:20]
        if isinstance(item, (dict, str))
    ]


def _store_row(data):
    release = _as_dict(data.get("release_date"))
    price = _as_dict(data.get("price_overview"))
    media = _as_dict(data.get("media_counts"))
    return {
        "name": _label(data.get("name")),
        "type": _label(data.get("type")),
        "short_description": _label(data.get("short_description"), 600),
        "coming_soon": release.get("coming_soon")
        if type(release.get("coming_soon")) is bool
        else None,
        "release_date": _label(release.get("date")),
        "platforms": _platforms(data),
        "is_free": data.get("is_free") if type(data.get("is_free")) is bool else None,
        "price": _label(price.get("final_formatted")),
        "currency": _label(price.get("currency")),
        "discount_pct": _number(price.get("discount_percent")),
        "screenshots": _number(media.get("screenshots")),
        "trailers": _number(media.get("movies")),
        "demo_count": len(data["demos"]) if isinstance(data.get("demos"), list) else None,
        "supported_languages": _label(data.get("supported_languages"), 900),
        **{
            key: _labels(data.get(key))
            for key in ("developers", "publishers", "genres", "categories")
        },
    }


def _review_row(data):
    sample, up, down = (_number(data.get(key)) for key in ("sample_size", "positive", "negative"))
    if None in (sample, up, down) or up + down != sample or sample > 50:
        return None
    summary = _as_dict(data.get("steam_query_summary"))
    topics = []
    entries = data.get("negative_topics")
    for item in entries if isinstance(entries, list) else []:
        topic = _label(_as_dict(item).get("topic"))
        count = _number(_as_dict(item).get("count"))
        if topic and count and count <= down:
            topics.append({"topic": topic, "count": count})
    return {
        "sample_size": sample,
        "positive": up,
        "negative": down,
        "sample_positive_pct": round(100 * up / sample, 1) if sample else None,
        "negative_topics": topics,
        "query_total": _number(summary.get("total_reviews")),
        "query_score": _label(summary.get("review_score_desc")),
    }


def _summary(rows):
    stores = [r["store"] for r in rows if r.get("store")]
    reviews = [r["reviews"] for r in rows if r.get("reviews")]
    topics = Counter(t for r in reviews for t in {item["topic"] for item in r["negative_topics"]})
    platforms = {}
    for system in _PLATFORMS:
        values = [s["platforms"][system] for s in stores if s["platforms"][system] is not None]
        platforms[system] = {"supported": sum(values), "known": len(values)}
    media = {}
    for key in ("screenshots", "trailers"):
        values = [s[key] for s in stores if s[key] is not None]
        media[key] = {"median": median(values) if values else None, "known": len(values)}
    return {
        "store_count": len(stores),
        "review_count": len(reviews),
        "nonempty_samples": sum(r["sample_size"] > 0 for r in reviews),
        "platforms": platforms,
        "media": media,
        "negative_topics": [
            {"topic": key, "apps": count}
            for key, count in sorted(topics.items(), key=lambda item: (-item[1], item[0]))
        ],
    }


def _compare(root, apps, language, country):
    if (
        not isinstance(apps, list)
        or not 1 <= len(apps) <= 5
        or not all(isinstance(x, str) for x in apps)
    ):
        raise ValueError("请传入 1 至 5 个字符串形式的公开 AppID")
    rows, seen = [], set()
    for index, raw in enumerate(apps, 1):
        num = int(raw) if re.fullmatch(r"[1-9][0-9]{0,9}", raw) else 0
        if not 0 < num < 2**32 or num in seen:
            rows.append(
                {
                    "index": index,
                    "app_id": num if num in seen else None,
                    "status": "skipped",
                    "errors": ["重复 AppID" if num in seen else "无效 AppID"],
                }
            )
            continue
        seen.add(num)
        page = _public(root, num, "store", language, country)
        reviews = _public(root, num, "reviews", language, country)
        shop = _store_row(page) if page else None
        ratings = _review_row(reviews) if reviews else None
        errors = []
        if shop is None:
            errors.append("未取得该地区的公开商店资料")
        if ratings is None:
            errors.append("未取得可用的公开评价样本")
        rows.append(
            {
                "index": index,
                "app_id": num,
                "url": _url(num, language, country),
                "status": ("ok", "partial", "unavailable")[len(errors)],
                "store": shop,
                "reviews": ratings,
                "errors": errors,
            }
        )
    return {
        "ok": any(row["status"] in {"ok", "partial"} for row in rows),
        "rows": rows,
        "summary": _summary(rows),
        "scope": _SCOPE
        + " 国家代码仅用于商店。各游戏分别取指定语言最近一页至多 50 条评价，含非 Steam 购买。"
        "样本好评率不代表官方好评率。差评关键字可重叠，汇总统计命中的游戏数。未知数据不计入分母。",
    }


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    """Look at public storefront data only. Never retry or alter a draft."""
    if cfg.get("sample"):
        raise ValueError("示例项目仅供离线演练")
    if action not in {"verify", "compare"} or opts.keys() - (
        {"language", "country"} | ({"apps"} if action == "compare" else set())
    ):
        raise ValueError("未知商店核对动作或不支持的参数")
    language, country = opts.get("language", "schinese"), opts.get("country", "US")
    if (
        not isinstance(language, str)
        or not re.fullmatch("[a-z][a-z-]{1,29}", language)
        or language == "all"
    ):
        raise ValueError("请指定一个 Steam 语言代码，如 schinese 或 english")
    if not isinstance(country, str) or not re.fullmatch("[A-Za-z]{2}", country):
        raise ValueError("country 应为两位国家代码")
    country = country.upper()
    data = (
        _verify(root, cfg, language, country)
        if action == "verify"
        else _compare(root, opts.get("apps"), language, country)
    )
    return {"action": action, "language": language, "country": country, **data}
