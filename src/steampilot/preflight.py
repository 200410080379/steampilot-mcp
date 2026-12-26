"""Read-only preflight for one exported game directory.

Only the Python standard library and the existing SteamPipe inventory are needed.
This check neither consumes a project file nor creates an upload approval.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from . import pipe

_MAX_RULES = 128
_LIMIT = 20


def _paths(items, *, pattern=False):
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > _MAX_RULES:
        raise ValueError("每类最多 128 条文件规则")
    if any(not isinstance(s, str) or len(s) > 512 for s in items):
        raise ValueError("每条规则必须是最多 512 个字符的字符串")
    return list(dict.fromkeys(pipe._relative(s, pattern=pattern) for s in items))


def _payload_digest(platform, launch, files):
    # A different checkout directory or mtime must not invalidate the payload.
    rows = [
        [f["path"], f["size"], f["sha256"], f["executable"] if platform != "windows" else None]
        for f in files
    ]
    value = ["steampilot-payload-v1", platform, launch, rows]
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def check_build(
    root: Path,
    *,
    directory: str,
    platform: str,
    launch: str,
    required: list[str] | None = None,
    forbidden: list[str] | None = None,
    godot_forbidden: list[str] | None = None,
    fingerprint: bool = False,
    expected_digest: str | None = None,
    offset: int = 0,
) -> dict:
    """Inspect a dedicated payload folder with no exclusions, staging or external tools."""
    if platform not in ("windows", "linux", "macos"):
        raise ValueError("请选择 windows、linux 或 macos")
    if type(offset) is not int or offset < 0 or type(fingerprint) is not bool:
        raise ValueError("offset 应为非负整数，fingerprint 应为布尔值")
    if expected_digest is not None and (
        not isinstance(expected_digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", expected_digest)
    ):
        raise ValueError("预期摘要必须是 64 位十六进制 SHA-256")
    directory, launch = pipe._relative(directory), pipe._relative(launch)
    required = _paths(required)
    forbidden = _paths(forbidden, pattern=True)
    godot_rules = pipe._godot_patterns([] if godot_forbidden is None else godot_forbidden)
    root = Path(root).resolve(strict=True)
    # No synthetic Steam IDs or guessed credentials. The inventory is read in place.
    depot = {
        "id": "payload",
        "root": directory,
        "platform": platform,
        "launch": launch,
        "exclude": [],
    }
    issues = []
    pipe._inventory(
        root, depot, forbidden, issues, None, fingerprint or expected_digest is not None
    )
    pack_result = pipe._check_packs(root, [depot], godot_rules, issues)
    files = depot["files"]
    sizes = {item["path"]: item["size"] for item in files}
    for name in required:
        if name == launch:
            continue
        if name not in sizes or sizes[name] == 0:
            missing = name not in sizes
            issues.append(
                pipe._issue(
                    "required_missing" if missing else "required_empty",
                    "缺少指定的文件或路径大小写不符。" if missing else "指定的必要文件为空。",
                    "检查导出步骤和安装相对路径，重新构建后复查。",
                    f"{directory}/{name}",
                )
            )
    digest = None
    if (fingerprint or expected_digest is not None) and pipe._ok(issues):
        digest = _payload_digest(platform, launch, files)
        if expected_digest is not None and digest != expected_digest.lower():
            issues.append(
                pipe._issue(
                    "payload_changed",
                    "交付目录与预期摘要不符。",
                    "复核平台、启动路径和构建产物。不要直接替换已批准的摘要。",
                    directory,
                )
            )
            digest = None
    issues.sort(key=lambda i: ("error", "warn", "manual", "info").index(i["level"]))
    levels = Counter(i["level"] for i in issues)
    codes = Counter(i["code"] for i in issues)
    page = issues[offset : offset + _LIMIT]
    return {
        "ok": not levels["error"],
        "grade": "blocked"
        if levels["error"]
        else "needs_review"
        if levels["warn"] or levels["manual"]
        else "local_checks_clear",
        "scope": "exported_files_only",
        "external_effect": "none",
        "platform": platform,
        "godot_pack_check": pack_result,
        "files": len(files),
        "bytes": sum(sizes.values()),
        "digest": digest,
        "digest_verified": digest is not None and expected_digest is not None,
        "counts": {k: levels[k] for k in ("error", "warn", "manual", "info")},
        "rules": dict(sorted(codes.items())),
        "issues": page,
        "next_offset": offset + len(page) if offset + len(page) < len(issues) else None,
        "unverified": ["game_launch", "archive_contents", "store_metadata", "steamworks_status"],
    }
