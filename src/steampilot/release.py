"""Offline release decisions. Keep manual evidence separate from verified facts."""

from __future__ import annotations

import html
from collections import Counter
from datetime import date
from pathlib import Path

from . import pipe, project, store
from .common import atomic, output, pretty

DOCS = "https://partner.steamgames.com/doc/"
REVIEW = DOCS + "store/review_process?l=schinese"

# Manual confirmations are project annotations, never substitutes for machine checks.
STEPS = [
    (
        "access",
        "基础",
        "账号和应用权限",
        "确认 Steamworks 协议、收款及税务状态、产品类型与团队权限。不要在这里填写任何凭据。",
        "gettingstarted",
    ),
    (
        "survey",
        "商店",
        "内容声明",
        "根据实际交付情况核实内容问卷、AI 使用、分级及可用区域。",
        "gettingstarted/contentsurvey",
    ),
    (
        "platform",
        "商店",
        "平台与语言",
        "逐个平台核对系统要求、输入设备与无障碍配置，确认配音、字幕和界面语言。",
        "store/review_process",
    ),
    (
        "media",
        "商店",
        "素材与实际玩法",
        "检查玩法截图、预告片、胶囊图和本地化预览。标明尚未实装的内容。",
        "store/assets",
    ),
    (
        "page",
        "商店",
        "商店页审核",
        "在后台保存并预览各语言，再由负责人确认送审。记录的是审核通过状态。",
        "store/review_process",
    ),
    (
        "package",
        "版本",
        "内容包关联",
        "核对开发者包与玩家包对应的内容仓库，确保每个平台下载正确文件。",
        "store/review_process",
    ),
    (
        "default",
        "版本",
        "确认默认分支",
        "手动确认默认分支 BuildID，测试分支上传成功不能代替这一步。",
        "sdk/uploading",
    ),
    (
        "install",
        "版本",
        "真实安装与启动",
        "在干净设备从 Steam 安装、启动和退出，复测存档、成就、联机及所支持平台。",
        "store/review_process",
    ),
    (
        "review",
        "版本",
        "版本审核",
        "附上必要的测试路径与玩法说明，按 Valve 反馈整改，确认游戏版本审核通过。",
        "store/review_process",
    ),
    (
        "price",
        "发行",
        "价格和发行条件",
        "确认定价审批、发售折扣、适用的等待期与即将推出页面展示期。",
        "store/releasing",
    ),
    (
        "demo",
        "发行",
        "试玩版关联",
        "确认本体与 Demo 独立 ID、支持范围。上线后检查本体页是否需重新发布以显示下载按钮。",
        "store/application/demos",
    ),
    (
        "launch",
        "发行",
        "人工发布与回归",
        "负责人在 Steamworks 手动确认发布，核对公开页面、购买或下载入口与实际安装结果。",
        "store/releasing",
    ),
]


def checklist(cfg: dict) -> list[dict]:
    demo = cfg["kind"] == "demo"
    return [
        {
            "id": k,
            "section": stage,
            "title": title,
            "task": task,
            "done": k in cfg.get("confirmed", []),
            "url": DOCS + ref + "?l=schinese",
        }
        for k, stage, title, task, ref in STEPS
        if not (
            (k == "demo" and not demo)
            or (k == "price" and demo)
            or (k == "page" and demo and not cfg["store"]["separate_demo_page"])
        )
    ]


def check(root: Path, cfg: dict) -> dict:
    info = project.scan(root)
    issues = []

    def add(code, msg, fix, path, level="error"):
        issues.append(
            {
                "code": "project." + code,
                "level": level,
                "message": msg,
                "fix": fix,
                "path": path,
                "url": REVIEW,
            }
        )

    if cfg["app_id"] in [0, 480]:
        add(
            "appid",
            "尚未设置自己的 Steam AppID" if not cfg["app_id"] else "配置中仍为测试 AppID 480",
            "核实 Steamworks 分配给该产品的编号。",
            "app_id",
        )
    if cfg["kind"] == "demo" and (not cfg["base_app_id"] or cfg["base_app_id"] == cfg["app_id"]):
        add("demo", "试玩版与本体需要不同的 AppID", "请检查本体编号和试玩版编号。", "base_app_id")
    for hint in info["app_ids"]:
        if hint["app_id"] != cfg["app_id"]:
            add(
                "engine_id",
                f"发现不同的开发用 AppID {hint['app_id']}",
                "确认属于哪个项目，开发用 steam_appid.txt 不应随游戏交付。",
                hint["file"],
                "warn",
            )
    if not cfg["game_languages"]:
        add("languages", "未列出游戏内支持语言", "根据实际语言选项填写。", "game_languages", "warn")
    if info["truncated"]:
        add("scan", "项目探索范围已截断", "改用更具体的游戏根目录。", "project", "info")
    if not cfg.get("release_date"):
        add(
            "date",
            "尚未填写预计发行日",
            "可在项目中填入目标日以倒排准备计划。",
            "release_date",
            "info",
        )
    if cfg.get("sample"):
        add(
            "sample",
            "正在检查虚构示例，所有编号和文件都只供演练",
            "实际发行请对自己的目录运行 init。",
            "sample",
            "info",
        )
    if (
        cfg["build"]["store_depots"]
        and cfg["build"]["dev_depots"]
        and set(cfg["build"]["dev_depots"]) != set(cfg["build"]["store_depots"])
    ):
        add(
            "packages",
            "商店包与开发者包包含不同的内容仓库",
            "在 Steamworks Packages 中核对关联，以实际后台记录为准。",
            "build.store_depots",
        )
    for inspect in (store.audit, pipe.audit):
        try:
            issues.extend(inspect(root, cfg))
        except (ValueError, OSError, TypeError) as exc:
            add("incomplete", "该模块未能完成检查", str(exc)[:200], inspect.__module__)
    issues.sort(key=lambda x: ("error", "warn", "manual", "info").index(x["level"]))
    summary = Counter(i["level"] for i in issues)
    todo = checklist(cfg)
    return {
        "title": cfg["title"],
        "app_id": cfg["app_id"],
        "kind": cfg["kind"],
        "revision": project.revision(cfg),
        "ok": not summary["error"],
        "status": "发现本地阻断项" if summary["error"] else "未发现本地阻断项，仍需人工验证",
        "counts": {x: summary[x] for x in ("error", "warn", "manual", "info")},
        "pending": sum(not x["done"] for x in todo),
        "checklist": todo,
        "discovery": info,
        "issues": issues,
        "scope": "本地静态检查和自行勾选记录，未读取后台审核状态，未安装或运行游戏。",
    }


def report(root: Path, cfg: dict) -> dict:
    result = check(root, cfg)
    esc = html.escape
    head = (
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
    )
    css = """body{margin:35px auto;padding:0 20px;max-width:940px;font:16px/1.65 sans-serif;color:#1c3040;background:#fafbf9}
    h1,h2{line-height:1.35}h2{border-top:2px solid #124c56;padding-top:20px}
    article{padding:13px 16px;margin:8px 0;background:white;border-left:4px solid #548b8b;break-inside:avoid}
    .error{border-color:#ba412a}.warn{border-color:#dd8c22}small,code{color:#476075}a{color:#07665d}
    section,article,p{overflow-wrap:anywhere}p{margin:6px 0}"""
    title = esc(cfg["title"])
    entries = []
    labels = {"warn": "注意", "error": "阻断", "info": "提示", "manual": "人工复核"}
    for i in result["issues"]:
        ref = i.get("url", REVIEW)
        url = esc(ref if ref.startswith(DOCS) else REVIEW, quote=True)
        entries.append(
            f'<article class="{i["level"]}"><small>{labels[i["level"]]} · {esc(i["code"])}</small> <b>{esc(i["message"])}</b><p>{esc(i["fix"])}</p><code>{esc(i.get("path", ""))}</code> · <a href="{url}">官方说明</a></article>'
        )
    steps = "".join(
        f"<article>{'已确认' if x['done'] else '待确认'} · <b>{x['title']}</b><p>{x['task']}</p></article>"
        for x in result["checklist"]
    )
    doc = f'<!doctype html><html lang="zh-CN"><head>{head}<title>SteamPilot · {title}</title><style>{css}</style></head><body><section>SteamPilot · {date.today()} · AppID {cfg["app_id"]}<h1>{title}</h1><strong>{result["status"]}</strong><p>{result["scope"]}</p><h2>检查记录 · {len(entries)}</h2>{"".join(entries)}<h2>人工清单 · 待确认 {result["pending"]}</h2>{steps}</section></body></html>'
    atomic(output(root, "reports/review.html"), doc)
    atomic(output(root, "reports/review.json"), pretty(result))
    return {
        "paths": [".steampilot/reports/review.html", ".steampilot/reports/review.json"],
        "counts": result["counts"],
        "status": result["status"],
    }


def handoff(root: Path, cfg: dict) -> dict:
    """Export paste-ready materials without copying private builds or financial files."""
    files = {}
    page = cfg["store"]
    for lang in page["languages"]:
        copy = page["texts"].get(lang, {})
        for k in ("short", "long"):
            files[f"{lang}/{k}.txt"] = copy.get(k, "")
    files["achievements.json"] = pretty(page["achievements"])
    files["assets.json"] = pretty({k: page[k] for k in ("assets", "screenshots", "trailers")})
    files["metadata.json"] = pretty(
        {
            "title": cfg["title"],
            "app_id": cfg["app_id"],
            "base_app_id": cfg["base_app_id"],
            "kind": cfg["kind"],
            "platforms": cfg["platforms"],
            "game_languages": cfg["game_languages"],
            "tags": page["tags"],
            "features": page["features"],
        }
    )
    files["checklist.md"] = "# Steamworks\n\n" + "\n".join(
        f"- [{'x' if t['done'] else ' '}] [{t['title']}]({t['url']})　{t['task']}"
        for t in checklist(cfg)
    )
    # Keep each revision separate so stale translations cannot silently reappear.
    dest = "handoff/" + project.revision(cfg)[:16] + "/"
    for filename, data in files.items():
        atomic(output(root, dest + filename), data)
    return {
        "directory": ".steampilot/" + dest,
        "files": sorted(files),
        "scope": "仅供人工核对和粘贴；素材为路径清单，未复制原件或向 Steam 写入。",
    }
