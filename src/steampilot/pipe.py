"""Offline SteamPipe preflight. Only preview/upload can start SteamCMD.

A reviewed manifest binds the destination and the exact bytes copied into
a private staging directory. Never pass a project-supplied VDF to SteamCMD.
"""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import os
import plistlib
import re
import stat
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import godot_pack
from .common import atomic, limited_text, output, pretty, safe

_DOC = "https://partner.steamgames.com/doc/sdk/uploading?l=schinese"
_SYSTEMS = {"windows", "linux", "macos"}
_BLOCKED = {
    ".git",
    ".svn",
    ".hg",
    ".ssh",
    ".aws",
    ".steampilot",
    "steam-pilot.json",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".env",
    "id_rsa",
    "id_ed25519",
    "config.vdf",
    "loginusers.vdf",
    "steam_appid.txt",
    "credentials.json",
    "secrets.json",
}
_SECRET_EXT = {".key", ".pem", ".p12", ".pfx", ".jks", ".keystore", ".mobileprovision"}
_BAD_NAME = re.compile(r'[\x00-\x1f\x7f:<>|"\ud800-\udfff]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.IGNORECASE)
_MANIFEST = "build/manifest.json"
# A Git LFS pointer is a small text file, not the materialized release asset.
_LFS_POINTER = re.compile(
    rb"version https://git-lfs\.github\.com/spec/v1\r?\n"
    rb"(?:ext-[0-9]+-[A-Za-z0-9._-]+ [^\r\n]+\r?\n)*"
    rb"oid sha256:[0-9a-f]{64}\r?\nsize [0-9]+\r?\n?"
)


def _issue(code, message, fix, path="build", level="error"):
    return {
        "level": level,
        "code": "pipe." + code,
        "message": message,
        "fix": fix,
        "path": path,
        "url": _DOC,
    }


def _ok(issues):
    return not any(i["level"] == "error" for i in issues)


def _id(value):
    return type(value) is int and 0 < value < 2**32


def _relative(value, *, pattern=False):
    if not isinstance(value, str) or not value.strip() or _BAD_NAME.search(value):
        raise ValueError("需要非空的项目相对路径")
    path = value.replace("\\", "/")
    for part in path.split("/"):
        if not part or part.endswith((" ", ".")) or _RESERVED.fullmatch(part):
            raise ValueError("不能使用空段、点目录、父目录或设备名")
        if not pattern and ("*" in part or "?" in part):
            raise ValueError("文件名不能包含通配符")
        if pattern and ("[" in part or "]" in part):
            raise ValueError("匹配规则只支持 * 和 ? 通配符")
    return path


def _patterns(value):
    if not isinstance(value, list):
        raise TypeError("匹配规则必须为字符串数组")
    return [_relative(s, pattern=True) for s in value]


def _matches(name, pattern):
    subject = name if "/" in pattern else name.rsplit("/", 1)[-1]
    return fnmatch.fnmatchcase(subject.casefold(), pattern.casefold())


def _secret(name):
    leaf = name.casefold()
    return (
        leaf in _BLOCKED
        or leaf.startswith((".env.", "ssfn", "steamguard"))
        or Path(leaf).suffix in _SECRET_EXT
    )


def _read_file(path: Path, copy_to: Path | None, *, fingerprint: bool):
    """Reject links and special files before opening. Hash the bytes actually staged."""
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError("不打包链接、设备或特殊文件")
    result = {"size": st.st_size, "executable": bool(st.st_mode & 0o111)}
    pointer_sized = 120 <= st.st_size <= 1024
    if not fingerprint and not pointer_sized:
        return result
    h = hashlib.sha256()
    with path.open("rb") as source:
        if not os.path.samestat(st, os.fstat(source.fileno())):
            raise ValueError("文件在读取前被替换")
        if pointer_sized:
            prefix = source.read(1025)
            if len(prefix) != st.st_size:
                raise ValueError("文件在读取期间变化")
            if _LFS_POINTER.fullmatch(prefix):
                return {**result, "lfs_pointer": True}
            if not fingerprint:
                return result
            source.seek(0)
        target = None
        if copy_to is not None:
            copy_to.parent.mkdir(parents=True, exist_ok=True)
            target = copy_to.open("xb")
        try:
            while chunk := source.read(1024 * 1024):
                h.update(chunk)
                if target is not None:
                    target.write(chunk)
        finally:
            if target is not None:
                target.close()
        after = os.fstat(source.fileno())
        if (st.st_size, st.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("文件在读取期间变化")
    if copy_to is not None:
        copy_to.chmod(0o755 if result["executable"] else 0o644)
    return {**result, "sha256": h.hexdigest()}


def _bundle_launcher(tree: Path, depot: dict):
    """Resolve a declared executable before considering other macOS bundle files."""
    bundle = depot["launch"]
    prefix = bundle + "/Contents/MacOS/"
    metadata = bundle + "/Contents/Info.plist"
    records = {entry["path"]: entry for entry in depot["files"]}
    if metadata in records or metadata in depot["excluded"]:
        try:
            if metadata not in records:
                raise ValueError("Excluded Info.plist")
            with safe(tree, metadata).open("rb") as f:
                data = f.read(1_048_577)
            if len(data) > 1_048_576:
                raise ValueError("Oversized Info.plist")
            expected = records[metadata].get("sha256")
            if expected and expected != hashlib.sha256(data).hexdigest():
                raise ValueError("Info.plist changed")
            info = plistlib.loads(data)
            name = info.get("CFBundleExecutable") if isinstance(info, dict) else None
            if not isinstance(name, str) or "/" in _relative(name):
                raise ValueError("Invalid CFBundleExecutable")
        except (
            ValueError,
            TypeError,
            OSError,
            plistlib.InvalidFileException,
            ExpatError,
            RecursionError,
            OverflowError,
            IndexError,
            KeyError,
        ):
            raise ValueError("Invalid bundle metadata") from None
        return records.get(prefix + name)
    # Preserve a manual check for old exported bundles without metadata.
    return next(
        (
            f
            for name, f in records.items()
            if name.startswith(prefix)
            and "/" not in name[len(prefix) :]
            and not name[len(prefix) :].startswith(".")
        ),
        None,
    )


def _inventory(root, depot, forbidden, issues, stage, fingerprint):
    number, directory = depot["id"], depot["root"]
    tree = safe(root, directory)
    if os.name == "nt":
        for parent in (tree, *tree.parents):
            if parent == root:
                break
            if parent.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("不能通过 Windows 联接点或重解析点打包")
    if not tree.is_dir() or any(_secret(part) for part in directory.split("/")):
        raise ValueError("找不到有效的构建目录")
    included, excluded, names = [], [], set()
    hits = {p: 0 for p in depot["exclude"]}
    pending = [tree]
    while pending:
        here = pending.pop()
        for src in sorted(here.iterdir()):
            name = src.relative_to(tree).as_posix()
            if "\\" in name:
                raise ValueError("文件名包含反斜杠")
            _relative(name)
            label = f"{directory}/{name}"
            if src.is_symlink() or (
                os.name == "nt"
                and src.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                issues.append(
                    _issue(
                        "link", "构建目录中发现链接。", "在干净的导出目录中使用普通文件。", label
                    )
                )
                continue
            if src.is_dir():
                if _secret(src.name):
                    issues.append(
                        _issue(
                            "private_dir", "构建包含私有配置目录。", "重新导出到独立目录。", label
                        )
                    )
                else:
                    pending.append(src)
                continue
            matched = [p for p in hits if _matches(name, p)]
            if matched:
                excluded.append(name)
                for p in matched:
                    hits[p] += 1
                continue
            key = unicodedata.normalize("NFC", name.casefold())
            if key in names:
                issues.append(
                    _issue(
                        "collision",
                        "安装路径大小写或 Unicode 形式冲突。",
                        "重命名后重新构建。",
                        label,
                    )
                )
                continue
            names.add(key)
            if _secret(src.name):
                issues.append(
                    _issue(
                        "sensitive",
                        "发现潜在凭据、密钥或开发专用文件。",
                        "移出发布目录或显式排除该文件。",
                        label,
                    )
                )
                continue
            if any(_matches(name, p) for p in forbidden):
                issues.append(
                    _issue(
                        "demo_forbidden",
                        "命中开发者设置的 Demo 禁带规则。",
                        "移除该文件，或修正错误的规则。",
                        label,
                    )
                )
                continue
            if src.suffix.casefold() in {".pdb", ".dmp", ".log"}:
                issues.append(
                    _issue(
                        "debug",
                        "构建包含调试或日志文件。",
                        "检查内容，按需加入 exclude。",
                        label,
                        "warn",
                    )
                )
            target = stage / str(number) / name if stage else None
            details = _read_file(src, target, fingerprint=fingerprint)
            if details.get("lfs_pointer"):
                issues.append(
                    _issue(
                        "lfs_pointer",
                        "发现未还原为游戏资源的 Git LFS 指针。",
                        "在构建前取回 LFS 文件，重新导出并复查。",
                        label,
                    )
                )
                continue
            included.append({"path": name, **details})
    for pattern, count in hits.items():
        if not count:
            issues.append(
                _issue(
                    "unused_filter",
                    f"排除规则 {pattern} 没有匹配任何文件。",
                    "确认拼写和目录范围。",
                    directory,
                    "warn",
                )
            )
    depot["files"] = sorted(included, key=lambda item: item["path"])
    depot["excluded"] = sorted(excluded)
    if not included:
        issues.append(
            _issue("empty", f"内容仓库 {number} 为空。", "检查内容根目录和排除规则。", directory)
        )
    launch = depot["launch"]
    if launch:
        if depot["platform"] == "macos" and launch.endswith(".app"):
            try:
                found = _bundle_launcher(tree, depot)
            except ValueError:
                issues.append(
                    _issue(
                        "bundle_metadata",
                        "无法确定应用包声明的启动文件。",
                        "核对 Info.plist 是否有效、未被排除且含有 CFBundleExecutable。",
                        f"{directory}/{launch}/Contents/Info.plist",
                    )
                )
                return
            if found:
                issues.append(
                    _issue(
                        "bundle",
                        "已找到应用包内的程序。",
                        "请核对 Info.plist 的 CFBundleExecutable 和签名，再实际启动。",
                        f"{directory}/{launch}",
                        "manual",
                    )
                )
        else:
            found = next((f for f in included if f["path"] == launch), None)
        if not found:
            reason = "被排除" if launch in excluded else "不存在或大小写不同"
            issues.append(
                _issue(
                    "launch_missing",
                    f"启动文件 {reason}。",
                    "修正安装相对路径或排除规则。",
                    f"{directory}/{launch}",
                )
            )
        elif found["size"] == 0:
            issues.append(
                _issue(
                    "launch_empty",
                    "启动文件大小为零。",
                    "重新导出可执行程序。",
                    f"{directory}/{launch}",
                )
            )
        elif depot["platform"] != "windows" and not found["executable"]:
            issues.append(
                _issue(
                    "mode",
                    "当前文件没有可执行权限。",
                    "核对目标系统可执行权限，实机验证启动。",
                    f"{directory}/{launch}",
                    "warn",
                )
            )


def _godot_patterns(items):
    if not isinstance(items, list) or len(items) > 64:
        raise ValueError("Godot 包内禁带规则最多 64 条")
    if any(not isinstance(item, str) or len(item) > 512 for item in items):
        raise ValueError("Godot 包内规则须为 512 个字符以内的资源路径")
    paths = [unicodedata.normalize("NFC", item.removeprefix("res://")) for item in items]
    return list(dict.fromkeys(_patterns(paths)))


def _check_packs(root, depots, patterns, issues, stage=None):
    stats = {
        "requested": bool(patterns),
        "checked": 0,
        "entries": 0,
        "hits": 0,
        "incomplete": False,
    }
    if not patterns:
        return stats

    def matches(name):
        return any(_matches(name, pattern) for pattern in patterns)

    packs = [
        (depot, item)
        for depot in depots
        for item in depot["files"]
        if item["path"].lower().endswith(".pck")
    ]
    if not packs:
        issues.append(
            _issue(
                "pck_missing",
                "启用了包内检查，但交付清单中没有独立的 .pck 文件。",
                "核对导出选项。嵌入程序或其他格式的资源须单独检查。",
            )
        )
        stats["incomplete"] = True
        return stats
    for n, (depot, item) in enumerate(packs):
        relative = depot["root"] + "/" + item["path"]
        if n >= 64 or stats["entries"] >= 250_000:
            issues.append(
                _issue(
                    "pck_unchecked",
                    "本次资源包目录检查已达上限。",
                    "拆分交付目录，按包复核。",
                    relative,
                )
            )
            stats["incomplete"] = True
            break
        try:
            path = (
                safe(root, relative)
                if stage is None
                else safe(stage, str(depot["id"]) + "/" + item["path"])
            )
            result = godot_pack.inspect(path, item["size"], matches)
        except (OSError, ValueError, OverflowError):
            issues.append(
                _issue(
                    "pck_unchecked",
                    "无法完整核对 Godot 资源包目录。",
                    "仅支持独立的普通 Godot 4 PCK。请从源工程导出可核查的测试副本，复核打包设置。",
                    relative,
                )
            )
            stats["incomplete"] = True
            continue
        stats["checked"] += 1
        stats["entries"] += result["entries"]
        stats["hits"] += result["hits"]
        for name in result["examples"]:
            issues.append(
                _issue(
                    "pck_forbidden",
                    f"Godot 包内命中禁带规则，共 {result['hits']} 项。每包最多列出 20 项。",
                    "在 Godot 导出预设中排除对应资源，重建并复查。不要直接移除整个 PCK。",
                    f"{relative}::res://{name}",
                )
            )
    return stats


def _scan(root, cfg, *, stage=None, fingerprint=True):
    issues, depots, ids, supported, roots = [], [], set(), set(), []
    app, kind = cfg.get("app_id"), cfg.get("kind")
    base = cfg.get("base_app_id", 0)
    build = cfg.get("build", {})
    if not isinstance(build, dict):
        raise TypeError("build 必须为对象")
    branch = build.get("branch", "")
    if not _id(app) or kind not in ("game", "demo"):
        issues.append(
            _issue(
                "app", "无效的 AppID 或产品类型。", "填写正整数 AppID 及 game 或 demo。", "app_id"
            )
        )
    if kind == "demo" and (not _id(base) or app == base):
        issues.append(
            _issue(
                "demo_id",
                "Demo 与本体需要两个不同的有效 AppID。",
                "核对 Demo 的 AppID 和 base_app_id。",
                "base_app_id",
            )
        )
    if (
        not isinstance(branch, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{0,64}", branch)
        or branch.lower() in ("public", "default", "-")
    ):
        issues.append(
            _issue(
                "branch",
                "分支名无效，不能自动切换默认分支。",
                "留空仅上传，或填已存在的测试分支名。",
                "build.branch",
            )
        )
    forbidden = _patterns(build.get("demo_forbidden", [])) if kind == "demo" else []
    if kind == "demo" and not forbidden:
        issues.append(
            _issue(
                "demo_review",
                "未指定 Demo 禁带文件。",
                "添加 demo_forbidden 规则，并人工确认关卡及授权内容。",
                "build.demo_forbidden",
                "manual",
            )
        )
    platforms = cfg.get("platforms", [])
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(p, str) and p in _SYSTEMS for p in platforms)
    ):
        raise ValueError("platforms 须列出实际支持的 windows、linux 或 macos")
    records = build.get("depots")
    if not isinstance(records, list) or not records:
        raise ValueError("请配置 build.depots 内容仓库")
    for index, item in enumerate(records):
        field = f"build.depots[{index}]"
        if not isinstance(item, dict):
            raise TypeError("depot 必须为对象")
        number, system = item.get("id"), item.get("platform")
        if not _id(number) or number in ids:
            issues.append(
                _issue(
                    "depot_id",
                    "无效或重复的 DepotID。",
                    "核对 Steamworks 中的内容仓库编号。",
                    field + ".id",
                )
            )
            continue
        ids.add(number)
        if system != "shared" and system not in platforms:
            issues.append(
                _issue(
                    "platform",
                    "内容仓库平台与商店支持平台不符。",
                    "检查 platform 和 platforms。",
                    field + ".platform",
                )
            )
            continue
        try:
            directory = _relative(item.get("root"))
            prefix = directory.casefold() + "/"
            if any(prefix.startswith(other) or other.startswith(prefix) for other in roots):
                raise ValueError("多个内容仓库的目录相同或相互嵌套")
            roots.append(prefix)
            launch = _relative(item["launch"]) if item.get("launch") else ""
            if system == "shared" and launch:
                raise ValueError("shared 内容仓库不能指定平台启动文件")
            if launch:
                supported.add(system)
            depot = {
                "id": number,
                "platform": system,
                "root": directory,
                "launch": launch,
                "exclude": _patterns(item.get("exclude", [])),
            }
            _inventory(root, depot, forbidden, issues, stage, fingerprint)
            depots.append(depot)
        except ValueError as exc:
            issues.append(
                _issue(
                    "depot",
                    f"内容仓库 {number} 无法核对。{exc}",
                    "检查目录、文件类型和路径规则。",
                    field,
                )
            )
        except OSError:
            issues.append(
                _issue(
                    "read",
                    f"无法读取或暂存内容仓库 {number}。",
                    "检查权限、可用空间和文件状态。",
                    field,
                )
            )
    for platform in sorted(set(platforms) - supported):
        issues.append(
            _issue(
                "launch",
                f"{platform} 缺少启动项。",
                "在对应内容仓库填写安装后的 launch 文件路径。",
                "build.depots",
            )
        )
    for key in ("store_depots", "dev_depots"):
        values = build.get(key, [])
        if not isinstance(values, list) or not all(_id(v) for v in values):
            raise ValueError(f"{key} 须为 DepotID 数组")
        if not values:
            issues.append(
                _issue(
                    "packages",
                    "未提供包关联的内容仓库。",
                    "在 Steamworks 核对玩家包与开发者包，补填实际编号。",
                    "build." + key,
                    "manual",
                )
            )
        elif set(values) != ids:
            omitted = {d["id"] for d in depots if d["launch"]} - set(values)
            issues.append(
                _issue(
                    "package_mismatch",
                    f"包中缺少启动程序所在仓库 {sorted(omitted)}。"
                    if omitted
                    else f"包与构建的内容仓库差异为 {sorted(set(values) ^ ids)}。",
                    "确认是否有合法共享、可选或额外仓库，再核对关联。",
                    "build." + key,
                    "error" if omitted else "warn",
                )
            )
    # Shared depots mount alongside each OS-specific depot.
    owners = {}
    for depot in depots:
        systems = platforms if depot["platform"] == "shared" else [depot["platform"]]
        for system in systems:
            for item in depot["files"]:
                key = system, unicodedata.normalize("NFC", item["path"].casefold())
                if key in owners:
                    issues.append(
                        _issue(
                            "mount_collision",
                            f"{system} 同路径文件存在于仓库 {owners[key]} 和 {depot['id']}。",
                            "确认安装覆盖顺序或消除同名文件。",
                            item["path"],
                            "warn",
                        )
                    )
                owners[key] = depot["id"]
    depots.sort(key=lambda d: d["id"])
    manifest = {
        "schema": 1,
        "app_id": app,
        "kind": kind,
        "base_app_id": base,
        "branch": branch,
        "demo_forbidden": forbidden,
        "store_depots": sorted(build.get("store_depots", [])),
        "dev_depots": sorted(build.get("dev_depots", [])),
        "depots": depots,
        "file_count": sum(len(d["files"]) for d in depots),
        "bytes": sum(f["size"] for d in depots for f in d["files"]),
    }
    godot_rules = _godot_patterns(build.get("godot_forbidden", []))
    if godot_rules:
        manifest["godot_forbidden"] = godot_rules
        manifest["godot_pack_check"] = _check_packs(root, depots, godot_rules, issues, stage)
    return manifest, issues


# KeyValues 1. SteamPipe paths use literal backslashes, even before a quote.
_TOKEN = re.compile(
    r'(?P<space>\s+|//[^\n]*)|(?P<brace>[{}])|(?P<quoted>"[^"\r\n]*")|(?P<bare>[^\s"{}]+)'
)


def parse_vdf(text: str) -> dict:
    """Read a bounded KeyValues document without interpreting includes or conditions."""
    if len(text) > 2_000_000 or "\0" in text:
        raise ValueError("VDF 过大或含 NUL")
    stack = [{}]
    key = None
    offset = 1 if text.startswith("\ufeff") else 0
    while offset < len(text):
        token = _TOKEN.match(text, offset)
        if not token:
            raise ValueError(f"VDF 引号未闭合，位置 {offset}")
        offset = token.end()
        if token.lastgroup == "space":
            continue
        value = token.group()
        if token.lastgroup == "brace":
            if value == "}":
                if key is not None or len(stack) == 1:
                    raise ValueError("VDF 缺少值或右括号多余")
                stack.pop()
                continue
            if key is None or len(stack) >= 16:
                raise ValueError("VDF 缺少名称或嵌套过深")
            value = {}
        elif token.lastgroup == "quoted":
            value = value[1:-1]
        elif value.startswith(("#", "[")):
            raise ValueError("不解析 VDF 指令和条件表达式")
        if key is None:
            key = value.lower()
            if not key or key.startswith("#"):
                raise ValueError("无效的 VDF 键")
            continue
        if key in {"filemapping", "fileexclusion", "fileproperties", "installscript"}:
            stack[-1].setdefault(key, []).append(value)
        elif key in stack[-1]:
            raise ValueError("VDF 同一字段出现多次")
        else:
            stack[-1][key] = value
        key = None
        if isinstance(value, dict):
            stack.append(value)
    if len(stack) != 1 or key is not None or not stack[0]:
        raise ValueError("VDF 不完整")
    return stack[0]


def _reference(root, parent, value):
    """Resolve Steam's conventional ../content relative to the checked script."""
    if not isinstance(value, str) or not value or value.startswith(("/", "\\")):
        raise ValueError("VDF 仅支持项目内相对路径")
    parts = list(parent.relative_to(root).parts)
    for part in value.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise ValueError("VDF 引用了项目外目录")
            parts.pop()
        else:
            parts.append(_relative(part))
    return safe(root, "/".join(parts) or ".")


def _document(path, kind):
    if path.suffix.lower() != ".vdf" or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("请提供项目内的普通 .vdf 文件")
    tree = parse_vdf(limited_text(path))
    if set(tree) != {kind} or not isinstance(tree[kind], dict):
        raise ValueError(f"VDF 顶层必须为 {kind}")
    return tree[kind]


def _vdf_id(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[1-9][0-9]{0,9}", value)
        or not _id(int(value))
    ):
        raise ValueError("VDF 中的 AppID 或 DepotID 无效")
    return int(value)


def _maps(root, content, values):
    """LocalPath prefix, glob, DepotPath prefix, recursion flag."""
    result = []
    for item in values:
        if not isinstance(item, dict) or not all(isinstance(v, str) for v in item.values()):
            raise ValueError("FileMapping 格式不正确")
        src = _relative(item.get("localpath"), pattern=True)
        prefix, _, glob = src.rpartition("/")
        target = item.get("depotpath", ".").replace("\\", "/").rstrip("/")
        if not target or item.get("recursive", "0") not in ("0", "1"):
            raise ValueError("DepotPath 或 Recursive 无效")
        target = "" if target == "." else _relative(target) + "/"
        folder = _reference(root, content, prefix or ".")
        result.append((folder, glob, target, item.get("recursive") == "1"))
    return result


def _inspect(root, file, manifest, issues):
    path = safe(root, _relative(file))
    app = _document(path, "appbuild")
    appid = _vdf_id(app.get("appid"))
    branch = app.get("setlive", "")
    if not isinstance(branch, str) or not isinstance(app.get("depots"), dict):
        raise TypeError("缺少 Depots 或 SetLive 格式无效")
    expected = {d["id"]: d for d in manifest["depots"]}
    result = {"app_id": appid, "branch": branch, "preview": app.get("preview") == "1", "depots": []}

    def flag(code, msg, level="error"):
        issues.append(
            _issue("vdf_" + code, msg, "核对脚本与构建配置，重新生成预览清单。", file, level)
        )

    if appid != manifest["app_id"]:
        flag("app", f"VDF AppID 为 {appid}，与预期不一致。")
    if app.get("preview", "0") not in ("0", "1"):
        raise ValueError("VDF Preview 必须填写 0 或 1")
    if (
        branch != manifest["branch"] and not (result["preview"] and not branch)
    ) or branch.lower() in {"default", "public"}:
        flag("branch", "VDF 指向不同分支或默认分支。")
    if app.get("local"):
        flag("local", "外部脚本配置为本地内容服务器，请确认发布目标。", "manual")
    if "buildoutput" in app:
        _reference(root, path.parent, app["buildoutput"])
    default = _reference(root, path.parent, app.get("contentroot", "."))
    actual = {_vdf_id(key) for key in app["depots"]}
    if actual != set(expected):
        flag("depots", f"VDF 与预期 DepotID 的差异为 {sorted(actual ^ set(expected))}。")
    for key, block in app["depots"].items():
        num = int(key)
        source = path
        if isinstance(block, str):
            source = _reference(root, path.parent, block)
            block = _document(source, "depotbuild")
            if "depotid" not in block:
                raise ValueError("外部 DepotBuild 文件缺少 DepotID")
        if "depotid" in block and _vdf_id(block["depotid"]) != num:
            flag("id", f"脚本内 DepotID 与外层编号 {num} 不符。")
        content = (
            _reference(root, source.parent, block["contentroot"])
            if "contentroot" in block
            else default
        )
        maps = _maps(root, content, block.get("filemapping", []))
        filters = _patterns(block.get("fileexclusion", []))
        result["depots"].append(
            {
                "id": num,
                "content_root": content.relative_to(root).as_posix(),
                "mapping_count": len(maps),
                "exclude": filters,
            }
        )
        if block.get("installscript") or block.get("fileproperties"):
            flag(
                "custom",
                f"仓库 {num} 含安装脚本或自定义文件属性，生成的新脚本不会执行或继承这些配置。",
                "manual",
            )
        if num not in expected:
            continue
        depot = expected[num]
        depot_root = safe(root, depot["root"])
        if not maps or any(not parent.is_relative_to(depot_root) for parent, *_ in maps):
            flag("root", f"仓库 {num} ({depot['platform']}) 的文件映射超出预期目录或为空。")
            continue

        # Restrict comparisons to the configured inventory. Never walk a root from an imported script.
        def mapped(name, depot_root=depot_root, content=content, filters=filters, maps=maps):
            src = depot_root / name
            if not src.is_relative_to(content):
                return set()
            if any(_matches(src.relative_to(content).as_posix(), p) for p in filters):
                return set()
            targets = set()
            for folder, glob, target, recursive in maps:
                if not src.is_relative_to(folder) or not _matches(src.name, glob):
                    continue
                rel = src.relative_to(folder)
                if recursive or len(rel.parts) == 1:
                    targets.add(target + rel.as_posix())
            return targets

        missed = [f["path"] for f in depot["files"] if mapped(f["path"]) != {f["path"]}]
        extras = [n for n in depot["excluded"] if mapped(n)]
        if depot["launch"] in missed:
            flag("launch", f"仓库 {num} 的启动文件未按预期安装。")
        if missed:
            flag(
                "mapping",
                f"仓库 {num} 有 {len(missed)} 个文件缺少映射或目标路径不同，例如 {missed[0]}。",
            )
        if extras:
            flag("exclude", f"仓库 {num} 将包含 {len(extras)} 个应排除的文件，例如 {extras[0]}。")
    return result


def _render(manifest, preview=True, *, portable=False):
    """Executable VDF uses only constants, checked IDs and the validated test branch.

    The portable copy is for human review, always a preview, never passed to SteamCMD.
    """
    if portable and not preview:
        raise ValueError("仅支持导出预览脚本")
    lines = [
        '"AppBuild"',
        "{",
        f'    "AppID" "{manifest["app_id"]}"',
        '    "Desc" "SteamPilot reviewed snapshot"',
        '    "ContentRoot" "."' if portable else '    "ContentRoot" "content"',
        '    "BuildOutput" ".steampilot/build/steamcmd"'
        if portable
        else '    "BuildOutput" "output"',
    ]
    if preview:
        lines.append('    "Preview" "1"')
    elif manifest["branch"]:
        lines.append(f'    "SetLive" "{manifest["branch"]}"')
    lines.extend(['    "Depots"', "    {"])
    for depot in manifest["depots"]:
        lines.extend([f'        "{depot["id"]}"', "        {"])
        if portable:
            lines.append(f'            "ContentRoot" "{depot["root"]}"')
        lines.extend(
            [
                '            "FileMapping"',
                "            {",
                '                "LocalPath" "*"'
                if portable
                else f'                "LocalPath" "{depot["id"]}/*"',
                '                "DepotPath" "."',
                '                "Recursive" "1"',
                "            }",
            ]
        )
        if portable:
            lines.extend(f'            "FileExclusion" "{pattern}"' for pattern in depot["exclude"])
        lines.append("        }")
    return "\n".join([*lines, "    }", "}", ""])


def _compare(root, path, current, issues):
    old = safe(root, _relative(path))
    if old.suffix.lower() != ".json" or not old.is_file() or old.stat().st_nlink != 1:
        raise ValueError("请选择有效的历史 JSON 清单")
    data = json.loads(limited_text(old, 64_000_000))
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or not isinstance(data.get("depots"), list)
    ):
        raise ValueError("不是 SteamPilot v1 清单")
    if data.get("app_id") != current["app_id"] or data.get("kind") != current["kind"]:
        issues.append(
            _issue(
                "previous_app",
                "历史清单属于不同 AppID 或产品类型。",
                "选择同一产品上次核准的清单。",
                path,
            )
        )

    def index(manifest):
        answer = {}
        for depot in manifest["depots"]:
            if (
                not isinstance(depot, dict)
                or not _id(depot.get("id"))
                or not isinstance(depot.get("files"), list)
            ):
                raise ValueError("历史清单内容仓库格式错误")
            for item in depot["files"]:
                if not isinstance(item, dict) or not re.fullmatch(
                    "[a-f0-9]{64}", str(item.get("sha256"))
                ):
                    raise ValueError("历史清单缺少文件指纹")
                name = f"{depot['id']}/{_relative(item.get('path'))}"
                if name in answer:
                    raise ValueError("历史清单有重复文件记录")
                answer[name] = item["sha256"], item.get("executable")
        return answer

    before, after = index(data), index(current)
    diff = {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(k for k in after.keys() & before.keys() if after[k] != before[k]),
    }
    issues.append(
        _issue(
            "diff",
            f"上版对照：新增 {len(diff['added'])}、修改 {len(diff['changed'])}、移除 {len(diff['removed'])} 个文件。",
            "在 compare 结果复核具体 DepotID 和路径。",
            path,
            "info",
        )
    )
    if diff["removed"]:
        issues.append(
            _issue(
                "removed",
                f"较上版减少 {len(diff['removed'])} 个文件。",
                "检查移除列表，确认没有丢失入口或依赖。",
                path,
                "warn",
            )
        )
    if data.get("branch") != current["branch"]:
        issues.append(
            _issue(
                "branch_changed",
                "目标分支与历史清单不同。",
                "确认本次测试或仅上传的目标。",
                path,
                "warn",
            )
        )
    return diff


def _preview_diff(root, filename, manifest, issues):
    """Compare an explicit export of preview rows. Do not guess Valve binary formats."""
    path = safe(root, _relative(filename))
    if path.suffix.lower() != ".csv" or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("preview_listing 需要项目内的 UTF-8 CSV 文件")
    rows = csv.reader(io.StringIO(limited_text(path, 64_000_000), newline=""), strict=True)
    if next(rows, None) != ["depot_id", "path", "size"]:
        raise ValueError("预览 CSV 需要表头 depot_id,path,size")
    actual = {}
    for i, row in enumerate(rows, start=2):
        if len(row) != 3 or not re.fullmatch(r"[0-9]{1,20}", row[2]):
            raise ValueError(f"预览 CSV 第 {i} 条记录无效，size 应为字节数")
        key = f"{_vdf_id(row[0])}/{_relative(row[1])}"
        if key in actual:
            raise ValueError(f"预览 CSV 第 {i} 条记录重复")
        actual[key] = int(row[2])
    expected = {
        f"{depot['id']}/{item['path']}": item["size"]
        for depot in manifest["depots"]
        for item in depot["files"]
    }
    delta = {
        "missing": sorted(expected.keys() - actual.keys()),
        "unexpected": sorted(actual.keys() - expected.keys()),
        "size_mismatch": sorted(
            k for k in expected.keys() & actual.keys() if expected[k] != actual[k]
        ),
    }
    for field, label in (
        ("missing", "缺少"),
        ("unexpected", "额外包含"),
        ("size_mismatch", "大小不符"),
    ):
        paths = delta[field]
        if paths:
            issues.append(
                _issue(
                    "preview_" + field,
                    f"预览清单{label} {len(paths)} 个文件，例如 {paths[0]}。",
                    "核对 DepotID、安装相对路径和字节数，重新生成预览。",
                    filename,
                )
            )
    return delta


def _review(root, cfg, *, fingerprint=True, stage=None, previous=None, script=None):
    build = cfg.get("build")
    if not isinstance(build, dict):
        raise TypeError("缺少 build 配置")
    previous = previous or build.get("previous_manifest")
    script = script or build.get("source_vdf")
    manifest, issues = _scan(root, cfg, stage=stage, fingerprint=fingerprint or bool(previous))
    extra = {}
    if build.get("preview_listing"):
        extra["preview_diff"] = _preview_diff(root, build["preview_listing"], manifest, issues)
    if script:
        extra["script"] = _inspect(root, script, manifest, issues)
    if previous:
        extra.update(_compare(root, previous, manifest, issues))
    return dict(ok=_ok(issues), issues=issues, manifest=manifest, **extra)


def _digest(manifest):
    blob = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def _program(root, steamcmd, account):
    if (
        not isinstance(account, str)
        or not re.fullmatch(r"[A-Za-z0-9_]{2,64}", account)
        or account.lower() == "anonymous"
    ):
        raise ValueError("请指定已完成 Steam Guard 登录的构建账号名，不要输入密码")
    if not isinstance(steamcmd, (str, Path)):
        raise TypeError("需要提供 SteamCMD 绝对路径")
    exe = Path(steamcmd)
    if (
        not exe.is_absolute()
        or exe.is_symlink()
        or not exe.is_file()
        or exe.name.lower() not in {"steamcmd", "steamcmd.exe", "steamcmd.sh"}
        or not os.access(exe, os.X_OK)
        or exe.resolve().is_relative_to(root)
    ):
        raise ValueError("请明确指定项目外受信任的 SteamCMD 可执行文件绝对路径")
    return exe.resolve()


def _invoke(root, work, exe, account, manifest, preview):
    """Invoke only a generated script against a private, already hashed snapshot."""
    script = work / "build.vdf"
    if re.search(r'[+;"\x00-\x1f]', str(script)):
        raise ValueError("临时路径含有不适合 SteamCMD 的字符")
    script.write_text(_render(manifest, preview=preview), encoding="utf-8")
    logs = work / "output"
    logs.mkdir()
    args = [
        str(exe),
        "+@ShutdownOnFailedCommand",
        "1",
        "+@NoPromptForPassword",
        "1",
        "+login",
        account,
        "+run_app_build",
        str(script),
        "+quit",
    ]
    # Keep the cached-login user profile and system paths. Never inherit publisher,
    # financial, model or other host credentials into SteamCMD or its shell launcher.
    allowed_env = {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TERM",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "USERPROFILE",
        "USERNAME",
        "HOMEDRIVE",
        "HOMEPATH",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
    }
    env = {k: os.environ[k] for k in os.environ if k.upper() in allowed_env}
    # Never return SteamCMD console output. It can include account or session information.
    with tempfile.TemporaryFile() as console:
        try:
            proc = subprocess.run(
                args,
                shell=False,
                env=env,
                cwd=exe.parent,
                stdin=subprocess.DEVNULL,
                stdout=console,
                stderr=subprocess.STDOUT,
                timeout=3600,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return {
                "ok": False,
                "status": "unknown",
                "issues": [
                    _issue(
                        "steamcmd",
                        "SteamCMD 启动失败或超时，远端结果未知。",
                        "在后台确认构建记录，避免直接重试。",
                    )
                ],
            }
        console.seek(max(0, console.tell() - 256_000))
        report = console.read().decode("utf-8", errors="replace")
    marker = re.search(
        rf"(?im)^\s*Success!\s+AppID\s+{manifest['app_id']}\s+build complete\b([^\n]*)", report
    )
    build_id = re.search(r"\bBuildID\s*[:=]?\s*(\d+)", marker[1], re.IGNORECASE) if marker else None
    failed = re.search(r"(?im)^\s*(?:ERROR[!:]|FAILED\b|Steam Guard code:)", report)
    result = {"returncode": proc.returncode, "status": "unknown", "ok": False, "issues": []}
    if proc.returncode == 0 and not failed:
        if preview:
            saved = []
            for path in sorted(logs.glob("*.manifest")):
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_nlink != 1
                    or not re.fullmatch(r"[\w.-]+\.manifest", path.name)
                    or path.stat().st_size > 64_000_000
                ):
                    continue
                target = output(root, f"build/preview/{_digest(manifest)}/{path.name}")
                atomic(target, path.read_bytes())
                saved.append(target.relative_to(root).as_posix())
            result["artifacts"] = saved
            if marker or saved:
                result.update(ok=True, status="preview")
        elif build_id:
            result.update(ok=True, status="uploaded", build_id=int(build_id[1]))
    if not result["ok"]:
        result["issues"].append(
            _issue(
                "unconfirmed",
                "未取得足够的 SteamCMD 成功证据。",
                "检查账号登录状态和后台构建历史，勿假定上传或分支切换成功。",
            )
        )
    elif not preview and manifest["branch"]:
        result["issues"].append(
            _issue(
                "verify_branch",
                "已取得构建编号，测试分支生效状态待核对。",
                "在 Steamworks 查看分支绑定并测试安装。",
                "build.branch",
                "manual",
            )
        )
    return result


def _dispatch(root, cfg, action, opts):
    allowed = {
        "manifest": set(),
        "compare": {"previous"},
        "inspect": {"vdf"},
        "vdf": set(),
        "preview": {"steamcmd", "account", "confirm"},
        "upload": {"steamcmd", "account", "confirm"},
    }
    if action not in allowed or opts.keys() - allowed[action]:
        raise ValueError("未知 SteamPipe 动作或不支持的参数")
    if action == "compare" and not opts.get("previous"):
        raise ValueError("请选择历史清单 previous")
    if action == "inspect" and not opts.get("vdf"):
        raise ValueError("请选择项目内的 VDF 脚本")
    execute = action in {"preview", "upload"}
    if execute:
        if cfg.get("app_id") == 480:
            raise ValueError("Spacewar 示例 AppID 480 仅支持离线检查")
        if cfg.get("sample"):
            raise ValueError("演示项目仅供离线检查，不能调用 SteamCMD")
        exe = _program(root, opts.get("steamcmd"), opts.get("account"))
        if not opts.get("confirm"):
            raise ValueError("请先生成清单、核对目标，再显式传入 confirm")
    result = _review(root, cfg, previous=opts.get("previous"), script=opts.get("vdf"))
    manifest = result.pop("manifest")
    result.update(
        file_count=manifest["file_count"],
        bytes=manifest["bytes"],
        app_id=manifest["app_id"],
        branch=manifest["branch"],
    )
    if not result["ok"]:
        return result
    digest = _digest(manifest)
    result["digest"] = digest
    upload_token = f"UPLOAD:{manifest['app_id']}:{manifest['branch'] or '-'}:{digest}"
    if action == "manifest":
        target = output(root, _MANIFEST)
        baseline = cfg["build"].get("previous_manifest")
        if baseline and target.exists() and safe(root, baseline).samefile(target):
            raise ValueError("上版清单指向当前输出文件，请先独立保存历史清单")
        atomic(target, pretty(manifest))
        result.update(
            manifest=manifest,
            path=target.relative_to(root).as_posix(),
            upload_confirmation=upload_token,
        )
    elif action == "vdf":
        result["vdf"] = _render(manifest, portable=True)
        result["staged_vdf"] = _render(manifest)
    elif execute:
        preview = action == "preview"
        if opts.get("confirm") != (digest if preview else upload_token):
            raise ValueError("确认内容不匹配或文件已改变，请重新生成并审阅清单")
        with tempfile.TemporaryDirectory(prefix="steampilot-") as temp:
            work = Path(temp).resolve()
            if work.is_relative_to(root):
                raise ValueError("临时目录必须位于项目外")
            # Re-read and hash during copying, then execute only the private snapshot.
            staged = _review(root, cfg, stage=work / "content")
            if not staged["ok"] or _digest(staged["manifest"]) != digest:
                raise ValueError("暂存时清单发生变化，请重新核对")
            run_result = _invoke(root, work, exe, opts["account"], manifest, preview)
            result["issues"].extend(run_result.pop("issues"))
            result.update(run_result)
    return result


def _problem(exc):
    if isinstance(exc, (UnicodeError, json.JSONDecodeError, RecursionError)):
        message = "文件编码或 JSON 结构无效。"
    elif isinstance(exc, OSError):
        message = "本地读取、写入或暂存失败。"
    else:
        message = str(exc)
    return _issue("invalid", message, "检查 SteamPipe 配置、相对路径和文件内容，重新运行。")


def audit(root: Path, cfg: dict) -> list[dict]:
    """Read-only checks. Skip content hashing unless comparing with a baseline."""
    try:
        return _review(Path(root).resolve(strict=True), cfg, fingerprint=False)["issues"]
    except (TypeError, ValueError, OSError, RecursionError, csv.Error) as exc:
        return [_problem(exc)]


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    """Execution is restricted to explicit CLI commands or a trusted host Builder."""
    try:
        return _dispatch(Path(root).resolve(strict=True), cfg, action, opts)
    except (TypeError, ValueError, OSError, RecursionError, csv.Error) as exc:
        return {"ok": False, "issues": [_problem(exc)]}
