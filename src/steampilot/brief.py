"""Read-only release handoff. Summarize existing checks, never infer a release."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from . import project
from .common import CONFIG, safe

if TYPE_CHECKING:
    from .service import Workspace

_CHANGED = "核对期间项目或构建资料发生变化，已放弃混合结果。请待文件稳定后重新调用。"
_LEVELS = ("error", "warn", "manual", "info")


def _snapshot(root, cfg):
    """Watch configured references, including media that are not in the build digest."""
    build, store = cfg["build"], cfg["store"]
    paths = [
        CONFIG,
        *store["assets"].values(),
        *store["screenshots"],
        *store["trailers"],
        build["source_vdf"],
        build["previous_manifest"],
        build["preview_listing"],
    ]
    result = {}
    for name in paths:
        if not name:
            continue
        try:
            st = safe(root, name).stat()
            result[name] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except (OSError, ValueError):
            result[name] = None
    return result


def _counts(rows):
    counts = Counter(row["level"] for row in rows)
    return {k: counts[k] for k in _LEVELS}


def _public(space, cfg, requested, language):
    if not requested:
        return {"status": "not_requested"}
    if cfg["sample"]:
        return {"status": "sample_offline"}
    if not space.online:
        return {"status": "not_authorized"}
    try:
        page = space.run("market.verify", language=language, country="US")
    except (ValueError, OSError, RuntimeError):
        return {"status": "unavailable"}
    if page.get("app_id") != cfg["app_id"] or page.get("language") != language:
        raise ValueError(_CHANGED)
    expected = (
        cfg["base_app_id"]
        if cfg["kind"] == "demo" and not cfg["store"]["separate_demo_page"]
        else cfg["app_id"]
    )
    if page.get("public_app_id") != expected:
        raise ValueError(_CHANGED)
    # Keep field names rather than untrusted store copy in the decision summary.
    return {
        "status": page["status"],
        "public_app_id": expected,
        "language": language,
        "country": "US",
        "mode": page["mode"],
        "url": page["url"],
        **{
            k: [entry["field"] for entry in page[k]]
            for k in ("differences", "possible_fallback", "unknown", "unfilled")
        },
    }


def _publisher(space, cfg, requested, branch, expected):
    base = {
        "branch": branch,
        "expected_build_id": expected,
        "observed_build_id": None,
        "branch_status": "not_checked",
    }
    if not requested:
        return {**base, "status": "not_requested"}
    if not cfg["sample"] and not space.partner_read:
        return {**base, "status": "not_authorized"}
    try:
        state = space.run("branches.status")
    except (ValueError, OSError, RuntimeError):
        return {**base, "status": "unavailable"}
    mode = "sample" if cfg["sample"] else "live"
    if state.get("mode") != mode or state.get("app_id") != cfg["app_id"]:
        raise ValueError(_CHANGED)
    branches = state.get("branches", [])
    unique = [r["build_id"] for r in branches if r["branch"] == branch]
    actual = unique[0] if len(unique) == 1 else None
    if not branch:
        comparison = "not_selected"
    elif actual is None:
        comparison = "unknown"
    elif expected is None:
        comparison = "observed"
    else:
        comparison = "match" if actual == expected else "mismatch"

    # GetAppDepotVersions can return versions for unrelated branches, or records
    # with no branch tag. Absence from this response cannot prove lost entitlements.
    inventory = state.get("depots", [])
    desired = {d["id"] for d in cfg["build"]["depots"] if d["id"] > 0}
    present = {r["depot_id"] for r in inventory}
    tagged = {
        r["depot_id"]
        for r in inventory
        if branch and r.get("branch") == branch and r.get("manifest_id")
    }
    inventory = sorted(
        inventory, key=lambda r: (r["depot_id"] not in desired, r.get("branch") != branch)
    )
    branches = sorted(branches, key=lambda r: r["branch"] != branch)
    return {
        **base,
        "status": state["status"],
        "mode": mode,
        "fetched_at": state.get("fetched_at"),
        "observed_build_id": actual,
        "branch_status": comparison,
        "branches": [{"branch": r["branch"], "build_id": r["build_id"]} for r in branches[:30]],
        "expected_depot_ids": sorted(desired)[:80],
        "depot_records": inventory[:40],
        "depot_count": len(inventory),
        "branch_count": len(branches),
        "missing_from_response": sorted(desired - present)[:80] if inventory else None,
        "without_branch_manifest": sorted(desired - tagged)[:80] if branch else None,
        "truncated": len(inventory) > 40 or len(branches) > 30 or len(desired) > 80,
        "scope": "仅对照版本记录，缺少记录不代表缺少包权益。分支上的 BuildID 无法证明其内容与本地文件相同。",
    }


def _assessment(report, page, remote, sample, inventory_ok):
    issues = report["issues"]
    pending = [step for step in report["checklist"] if not step["done"]]
    notes = [
        "未独立核验 Valve 审核、实际开售、购买或下载权限。",
        "未从 Steam 安装、启动或测试玩法，也未证明本地内容已上传。",
    ]
    actions = []

    def add(level, source, task):
        actions.append({"level": level, "source": source, "action": task})

    if not inventory_ok:
        notes.append("本地构建清单不完整或存在阻断项，无法提供已核实的内容摘要。")
        if not any(row["code"].startswith("pipe.") and row["level"] == "error" for row in issues):
            add("error", "pipe.inventory", "清单构建失败，请复核文件权限、打包配置和导出状态。")
    if sample:
        notes.append("示例编号、构建和分支状态仅供本地演练。")
    if remote["branch_status"] == "mismatch":
        add(
            "error",
            "publisher.branch",
            "分支 BuildID 与预期不符。核对应用、分支和部署记录，暂停沿用该版本结论。",
        )
    elif remote["branch_status"] == "unknown":
        add(
            "manual",
            "publisher.branch",
            "未取得该分支唯一的当前版本，请由负责人到 Steamworks 核实。",
        )
    if remote.get("missing_from_response"):
        add(
            "warn",
            "publisher.depots",
            "有预期 DepotID 未出现在本次响应中，请核实内容仓库、共享方式和包关联。",
        )
    elif remote.get("without_branch_manifest"):
        add("manual", "publisher.depots", "部分仓库缺少目标分支的明确清单记录，请在后台核对。")
    if page["status"] == "different":
        add("warn", "public.differences", "请按所列差异逐项核对商店页语言、缓存与本地草稿。")
    for name, data, label in (
        ("public", page, "公开商店页"),
        ("publisher", remote, "发行商版本资料"),
    ):
        status = data["status"]
        if status == "not_requested":
            notes.append(f"没有请求{label}。")
        elif status in {"sample_offline", "not_authorized", "unavailable", "partial", "incomplete"}:
            notes.append(f"{label}未完整核对（{status}）。")
            if status != "sample_offline":
                add("manual", name, "检查查询授权、页面可见性和资料完整性，再核对" + label + "。")
    if page.get("possible_fallback") or page.get("unknown") or page.get("unfilled"):
        notes.append("部分公开字段缺失、可能语言回退或未填写本地对照值。")
    for prefix in ("pipe", "store", "project"):
        finding = next(
            (i for i in issues if i["code"].startswith(prefix + ".") and i["level"] != "info"), None
        )
        if finding:
            add(finding["level"], finding["code"], finding["fix"][:240])
    if pending:
        add(
            "manual",
            "checklist",
            "由负责人核对并记录：" + "、".join(x["title"] for x in pending[:4]),
        )
    actions.sort(key=lambda a: _LEVELS.index(a["level"]))
    if report["counts"]["error"] or any(a["level"] == "error" for a in actions):
        grade = "blocked"
    elif actions or sample or report["counts"]["warn"] or report["counts"]["manual"]:
        grade = "needs_review"
    else:
        grade = "local_checks_clear"
    if not actions:
        add("info", "manual", "请负责人最终核对实际安装、审核记录和发行状态。")
    return grade, actions, notes


def run(
    space: Workspace,
    *,
    branch: str | None = None,
    expected_build_id: int | None = None,
    public: bool = False,
    publisher: bool = False,
    language: str | None = None,
) -> dict:
    """Read a bounded handoff. Remote reads require separate consent and workspace permission."""
    if type(public) is not bool or type(publisher) is not bool:
        raise ValueError("public 和 publisher 必须显式使用布尔值")
    if branch is not None and (
        not isinstance(branch, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}", branch)
    ):
        raise ValueError("请指定要读取的准确分支名称")
    if language is not None and (
        not isinstance(language, str)
        or language == "all"
        or not re.fullmatch("[a-z][a-z-]{1,29}", language)
    ):
        raise ValueError("请指定一个 Steam 语言代码")
    root = space.root
    cfg = project.read(root)
    revision = project.revision(cfg)
    branch = branch or cfg["build"]["branch"] or None
    if expected_build_id is not None and (
        type(expected_build_id) is not int or not 0 < expected_build_id < 2**32 or not branch
    ):
        raise ValueError("核对版本需要正整数 BuildID 和明确的分支名称")
    if expected_build_id is not None and not publisher:
        raise ValueError("核对预期 BuildID 需要显式选择 publisher=true")
    language = language or cfg["store"]["primary"]
    files = _snapshot(root, cfg)

    def stable():
        if project.revision(project.read(root)) != revision or files != _snapshot(root, cfg):
            raise ValueError(_CHANGED)

    # pipe.vdf computes a fresh inventory and digest without writing a manifest.
    build = space.run("pipe.vdf")
    report = space.run("check")
    if report["revision"] != revision:
        raise ValueError(_CHANGED)
    stable()
    page = _public(space, cfg, public, language)
    stable()
    remote = _publisher(space, cfg, publisher, branch, expected_build_id)
    stable()
    after = space.run("pipe.vdf")
    if build != after:
        raise ValueError(_CHANGED)
    stable()

    grade, actions, notes = _assessment(report, page, remote, cfg["sample"], build["ok"])
    storefront = cfg["store"]
    local = cfg["build"]
    issues = report["issues"]
    evidence = {}
    for area in ("pipe", "store", "project"):
        subset = [item for item in issues if item["code"].startswith(area + ".")]
        evidence[area] = {
            "counts": _counts(subset),
            "omitted": max(0, len(subset) - 4),
            "findings": [
                {
                    "code": i["code"],
                    "level": i["level"],
                    "path": i["path"][:240],
                    "message": i["message"][:300],
                }
                for i in subset[:4]
            ],
        }
    return {
        "grade": grade,
        "mode": "sample" if cfg["sample"] else "project",
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "title": cfg["title"],
        "app_id": cfg["app_id"],
        "kind": cfg["kind"],
        "revision": revision,
        "counts": report["counts"],
        "project": evidence["project"],
        "build": {
            **evidence["pipe"],
            "inventory_ok": build["ok"],
            "digest": build.get("digest"),
            "bytes": build.get("bytes"),
            "file_count": build.get("file_count"),
            "configured_branch": local["branch"],
            "configured_depots": [
                {
                    "id": d["id"],
                    "platform": d["platform"],
                    "root": d["root"][:200],
                    "launch": d["launch"][:200],
                }
                for d in local["depots"][:20]
            ],
            "truncated": len(local["depots"]) > 20
            or len(local["store_depots"]) > 80
            or len(local["dev_depots"]) > 80,
            "previous_changes": {
                k: len(build[k]) for k in ("added", "changed", "removed") if k in build
            }
            or None,
            "preview_diff": {k: len(items) for k, items in build.get("preview_diff", {}).items()}
            or None,
            "vdf_app_id": build.get("script", {}).get("app_id"),
            "store_depots": local["store_depots"][:80],
            "dev_depots": local["dev_depots"][:80],
        },
        "store": {
            **evidence["store"],
            "languages": storefront["languages"],
            "assets": len(storefront["assets"]),
            "screenshots": len(storefront["screenshots"]),
            "trailers": len(storefront["trailers"]),
            "achievements": len(storefront["achievements"]),
        },
        "public": page,
        "publisher": remote,
        "manual": {
            "recorded": [s["id"] for s in report["checklist"] if s["done"]],
            "pending": [
                {"id": s["id"], "title": s["title"]} for s in report["checklist"] if not s["done"]
            ],
            "scope": "本地自报记录，不能替代实测或 Valve 的审核结果。",
        },
        "next_actions": actions,
        "unverified": notes,
        "scope": "只读交接摘要。分级不代表已上传、上线、通过审核或可玩，不会执行发布操作。",
    }
