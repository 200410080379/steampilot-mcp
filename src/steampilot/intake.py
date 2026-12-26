"""Bounded, read-only discovery. Never run game code or inspect account data."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import unicodedata
from collections import Counter
from pathlib import Path

from PIL import Image

from . import pipe, project, store
from .common import CONFIG, linked, safe

_MAX_ENTRIES = 20_000
_MAX_DEPTH = 10
_MAX_BYTES = 24 * 1024 * 1024
_MAX_PROBES = 320
_MAX_IMAGES = 120
_MAX_ROWS = 24
_SKIP = {
    "node_modules",
    "__pycache__",
    "obj",
    "temp",
    "tmp",
    "logs",
    "intermediate",
    "saved",
    "deriveddatacache",
    "vendor",
    "thirdparty",
    "third_party",
    "third-party",
    "steamapps",
    "steamcmd",
    "userdata",
    "appcache",
    "appdata",
    "cookies",
    "localconfig.vdf",
    "config.vdf",
    "loginusers.vdf",
    "steamclient.vdf",
    "registry.vdf",
    "secrets",
    "credentials",
    "private",
    "keys",
    "auth",
    "keystore",
    "backup",
    "backups",
    "cache",
    "caches",
    "passwords",
    "账户",
    "隐私",
    "密码",
    "密钥",
    "备份",
    "凭据",
}
_PRIVATE = re.compile(
    r"credential|password|passphrase|private.?key|api.?key|steamguard|secret|access.?token|cookie|sessionid|auth.?token|私钥|密码|密钥|凭据|令牌",
    re.IGNORECASE,
)
_RELEASE = re.compile(
    r"steam|release|publish|store|market|promo|capsule|screenshots?|trailer|愿望单|商店|宣传|发行|预告|截图|胶囊",
    re.IGNORECASE,
)
_OUTPUT = re.compile(
    r"^(?:builds?|dist|release|exports?|package[sd]?|content|payload|windows(?:noeditor)?|win(?:32|64)?|linux(?:64|noeditor)?|mac(?:os|osx)?|游戏导出|发行版)$",
    re.IGNORECASE,
)
_HELPERS = re.compile(
    r"^(?:unitycrashhandler|ue[45]prereq|crashreportclient|unins|vc_redist|vcredist|redistributable|steamcmd|setup|installer|dxsetup|unrealeditor|unityhub)|\.console\.exe$",
    re.IGNORECASE,
)
_SHOTS = re.compile(
    r"(?:^|[/ _.-])(?:screenshots?|screens?|gameplay|ss)(?:$|[/ _.-]|[0-9])|截图|实机画面",
    re.IGNORECASE,
)
_TRAILERS = re.compile(
    r"(?:^|[/ _.-])(?:trailers?|promo|teaser|gameplay)(?:$|[/ _.-]|[0-9])|预告|宣传片|实机演示",
    re.IGNORECASE,
)
_ROLES = {
    "header": ("header", "header_capsule", "capsule_header", "页首胶囊", "顶部胶囊"),
    "library_header": ("library_header", "libraryheader", "库页首", "库顶图"),
    "small": ("small", "small_capsule", "capsule_small", "小胶囊"),
    "main": ("main", "main_capsule", "capsule_main", "主胶囊"),
    "vertical": ("vertical", "vertical_capsule", "capsule_vertical", "竖版胶囊", "垂直胶囊"),
    "library_capsule": ("library_capsule", "librarycapsule", "库胶囊"),
    "library_hero": ("library_hero", "libraryhero", "库主图", "库背景"),
    "library_logo": ("library_logo", "librarylogo", "库标志", "库徽标"),
    "background": ("background", "page_background", "store_background", "商店背景"),
    "shortcut_icon": ("shortcut_icon", "shortcuticon", "快捷方式图标"),
    "app_icon": ("app_icon", "appicon", "应用图标"),
}
_GROUPS = (
    "engines",
    "builds",
    "vdfs",
    "assets",
    "screenshots",
    "trailers",
    "materials",
    "app_id_hints",
)
_IMAGE_EXT = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".ico": "ICO", ".webp": "WEBP"}
_MACH = {
    bytes.fromhex(h)
    for h in (
        "cffaedfe",
        "cefaedfe",
        "feedface",
        "feedfacf",
        "cafebabe",
        "cafebabf",
        "bebafeca",
        "bfbafeca",
    )
}


def _private(name):
    if name.casefold() == "steam_appid.txt":
        return False  # only read decimal evidence, never auto-select it
    return (
        name.startswith(".")
        or name.casefold() in _SKIP
        or pipe._secret(name)
        or _PRIVATE.search(name)
        or "\\" in name
        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in name)
    )


def _text_hint(value, limit=140):
    if (
        isinstance(value, str)
        and 0 < len(value.strip()) <= limit
        and value.isprintable()
        and not _PRIVATE.search(value)
        and not re.search(r"[<>{}]|https?://", value)
    ):
        return value.strip()
    return ""


def _id(value):
    return (
        int(value)
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value) and int(value) < 2**32
        else None
    )


class _Scan:
    def __init__(self, root):
        root = Path(root)
        if linked(root) or not root.is_dir():
            raise ValueError("请选择非链接的现有项目目录")
        self.root = root.resolve(strict=True)
        self.files = {}
        self.directories = set()
        self.unsafe = set()
        self.count = Counter(entries=0, probes=0, bytes_read=0, images=0, skipped=0, unreadable=0)
        self.rows = {k: [] for k in _GROUPS}
        self.ambiguities = []
        self.truncated = False

    def add(self, group, path, evidence, **extra):
        if len(self.rows[group]) >= _MAX_ROWS:
            self.truncated = True
            return
        self.rows[group].append({"path": path.as_posix(), "evidence": evidence, **extra})

    def walk(self):
        # Read at most a bounded number of directory entries, including skipped ones.
        pending = [Path(".")]
        while pending:
            folder = pending.pop()
            if self.count["entries"] >= _MAX_ENTRIES:
                self.truncated = True
                break
            try:
                parent = safe(self.root, folder)
                with os.scandir(parent) as children:
                    names = []
                    for child in children:
                        if self.count["entries"] >= _MAX_ENTRIES:
                            self.truncated = True
                            break
                        names.append(child.name)
                        self.count["entries"] += 1
            except (OSError, ValueError):
                self.unsafe.add(folder)
                self.count["unreadable"] += 1
                continue
            folders = []
            for name in sorted(names):
                path = folder / name
                if _private(name) or len(path.as_posix()) > 400:
                    self.count["skipped"] += 1
                    self.unsafe.add(folder)
                    continue
                try:
                    pipe._relative(name)
                    item = (parent / name).lstat()
                    if getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        raise ValueError
                    if stat.S_ISDIR(item.st_mode):
                        self.directories.add(path)
                        if (
                            name.casefold() in {"library", "packages"}
                            and "ProjectSettings" in names
                        ):
                            self.unsafe.add(folder)
                            self.count["skipped"] += 1
                        elif len(path.parts) >= _MAX_DEPTH:
                            self.truncated = True
                        else:
                            folders.append(path)
                    elif stat.S_ISREG(item.st_mode) and item.st_nlink == 1:
                        self.files[path] = item
                        if name.casefold() == "steam_appid.txt":
                            self.unsafe.add(folder)
                    else:
                        raise ValueError
                except (ValueError, OSError):
                    self.count["skipped"] += 1
                    self.unsafe.add(folder)
            pending.extend(
                sorted(
                    folders,
                    key=lambda f: (
                        not bool(_RELEASE.search(f.name) or _OUTPUT.fullmatch(f.name)),
                        str(f),
                    ),
                    reverse=True,
                )
            )

    def read(self, path, limit, *, prefix=False):
        item = self.files[path]
        if item.st_size > limit and not prefix:
            self.count["oversized"] += 1
            return b""
        n = min(limit, item.st_size)
        if self.count["probes"] >= _MAX_PROBES or self.count["bytes_read"] + n > _MAX_BYTES:
            self.truncated = True
            return b""
        self.count["probes"] += 1
        try:
            file = safe(self.root, path)
            if not os.path.samestat(item, file.lstat()):
                raise ValueError
            with file.open("rb") as stream:
                if not os.path.samestat(item, os.fstat(stream.fileno())):
                    raise ValueError
                data = stream.read(n)
            self.count["bytes_read"] += len(data)
            return data
        except (OSError, ValueError):
            self.count["unreadable"] += 1
            return b""

    def text(self, path, limit=512_000):
        try:
            return self.read(path, limit).decode("utf-8-sig")
        except UnicodeError:
            self.count["unreadable"] += 1
            return ""

    def engine(self, path):
        name = path.name.lower()
        title = version = ""
        if name == "project.godot":
            engine = "Godot"
            body = self.text(path)
            match = re.search(r'(?m)^\s*config/name\s*=\s*"([^"\n]+)"', body)
            if match:
                title = _text_hint(match[1])
            match = re.search(r'(?m)^\s*config/features\s*=\s*PackedStringArray\("([0-9.]+)"', body)
            if match:
                version = match[1][:24]
        elif path.suffix.lower() == ".uproject":
            engine = "Unreal Engine"
            title = _text_hint(path.stem)
            try:
                value = json.loads(self.text(path))
                if not isinstance(value, dict):
                    raise TypeError
                if re.fullmatch(r"[0-9.]{1,24}", str(value.get("EngineAssociation"))):
                    version = str(value["EngineAssociation"])
            except (ValueError, TypeError, RecursionError):
                self.count["unreadable"] += 1
                title = ""
        elif name == "projectversion.txt" and path.parent.name == "ProjectSettings":
            engine = "Unity"
            match = re.search(r"(?m)^m_EditorVersion:\s*([a-zA-Z0-9.]+)", self.text(path, 8192))
            if match:
                version = match[1][:48]
            settings = path.with_name("ProjectSettings.asset")
            if settings in self.files:
                match = re.search(r"(?m)^\s*productName:[ \t]*([^\r\n]+)", self.text(settings))
                if match:
                    title = _text_hint(match[1].strip().strip('"'))
        else:
            return
        self.add("engines", path, "项目标记文件", engine=engine, title=title, version=version)

    def vdf(self, path):
        try:
            tree = pipe.parse_vdf(self.text(path, 2_000_000))
            app = tree.get("appbuild")
            if isinstance(app, dict) and isinstance(app.get("depots"), dict):
                num = _id(app.get("appid"))
                ids = sorted(value for k in app["depots"] if (value := _id(k)) is not None)
                self.add(
                    "vdfs", path, "AppBuild / Depots", kind="app", app_id=num, depot_ids=ids[:32]
                )
                if num:
                    self.add("app_id_hints", path, "AppBuild.AppID", app_id=num)
                if len(ids) > 32:
                    self.truncated = True
            elif isinstance(tree.get("depotbuild"), dict):
                num = _id(tree["depotbuild"].get("depotid"))
                self.add("vdfs", path, "DepotBuild", kind="depot", depot_ids=[num] if num else [])
            else:
                self.add("vdfs", path, "未识别的构建脚本结构", kind="unknown")
        except (ValueError, RecursionError):
            self.add("vdfs", path, "无法安全解析，需手工核对", kind="unknown")

    def executable(self, path):
        name, ext = path.name.casefold(), path.suffix.lower()
        if _HELPERS.search(name) or not self.files[path].st_size:
            return
        launch = path.name
        folder = path.parent
        bundle = next((p for p in path.parents if p.suffix.lower() == ".app"), None)
        if bundle:
            if path.parent != bundle / "Contents" / "MacOS" or any(
                p.suffix.lower() == ".app" for p in bundle.parents
            ):
                return
            system, magic = "macos", _MACH
            folder, launch = bundle.parent, bundle.name
        elif ext == ".exe":
            system, magic = "windows", {b"MZ"}
        elif ext in {".sh", ".bat", ".cmd"} and _OUTPUT.fullmatch(folder.name):
            if (ext == ".sh" and folder.name.lower().startswith("linux")) or (
                ext != ".sh" and folder.name.lower().startswith("win")
            ):
                self.add(
                    "builds",
                    path,
                    "平台目录内的启动脚本候选，未执行或解析脚本",
                    platform="linux" if ext == ".sh" else "windows",
                    root=folder.as_posix(),
                    launch=launch,
                    confidence="review",
                )
            return
        elif ext in {".x86_64", ".appimage", ".x86"} or (
            not ext and _OUTPUT.fullmatch(folder.name) and self.files[path].st_mode & 0o111
        ):
            system, magic = "linux", {b"\x7fELF"}
        else:
            return
        header = self.read(path, 4, prefix=True)
        valid = any(header.startswith(m) for m in magic)
        if not valid and not ext and not bundle:
            return
        output_dir = any(_OUTPUT.fullmatch(p) for p in folder.parts)
        sibling = (
            path.with_suffix(".pck") in self.files
            or path.with_name(path.stem + "_Data") in self.directories
        )
        evidence = ["启动文件后缀或应用包"]
        if valid:
            evidence.append(
                {"windows": "MZ", "linux": "ELF", "macos": "Mach-O"}[system] + " 文件头"
            )
        if output_dir:
            evidence.append("构建目录名")
        if sibling:
            evidence.append("同名 .pck 或 _Data")
        if "binaries" in [p.lower() for p in folder.parts]:
            # An Unreal bootstrap executable often sits two or three levels above.
            output_dir = False
            evidence.append("Binaries 内部程序，安装根目录待确认")
        unsafe = folder in self.unsafe
        if unsafe:
            evidence.append("目录有未扫描或开发专用项目")
        high = (
            valid
            and (output_dir or sibling or bundle is not None)
            and folder != Path(".")
            and not unsafe
        )
        self.add(
            "builds",
            path,
            "、".join(evidence),
            platform=system,
            root=folder.as_posix(),
            launch=launch,
            confidence="high" if high else "review",
        )

    def image(self, path):
        rel = path.as_posix()
        shot = bool(_SHOTS.search(rel))
        named = _image_role(path)
        if not (shot or named or _RELEASE.search(rel) or len(path.parts) == 1):
            return
        if self.count["images"] >= _MAX_IMAGES:
            self.truncated = True
            return
        self.count["images"] += 1
        group = "screenshots" if shot else "assets"
        try:
            info = self.files[path]
            if info.st_size > 128 * 1024 * 1024:
                self.count["oversized"] += 1
                raise ValueError
            data = self.read(path, 128 * 1024, prefix=True)
            with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "ICO", "WEBP")) as img:
                width, height = img.size
                if width * height > store.MAX_PIXELS or getattr(img, "is_animated", False):
                    raise ValueError
                fmt = img.format
                alpha = "A" in img.getbands() or "transparency" in img.info
                if img.getexif().get(274, 1) in {5, 6, 7, 8}:
                    width, height = height, width
        except (
            OSError,
            SyntaxError,
            IndexError,
            EOFError,
            TypeError,
            ValueError,
            OverflowError,
            Image.DecompressionBombError,
        ):
            self.add(group, path, "图片头无法核对或超出读取限制", confidence="review", roles=[])
            return
        ext_matches = _IMAGE_EXT[path.suffix.lower()] == fmt
        if shot:
            roles = ["screenshot"]
            high = (
                ext_matches
                and fmt in {"PNG", "JPEG"}
                and width >= 1920
                and height >= 1080
                and width * 9 == height * 16
            )
        else:
            roles = [key for key, size in store.SIZES.items() if size == (width, height)]
            if (width, height) == (512, 512):
                roles.append("shortcut_icon")
            if (width == 1280 or height == 720) and "library_logo" not in roles:
                roles.append("library_logo")
            if not roles and not named:
                return
            high = bool(
                named
                and named in roles
                and (named != "library_logo" or alpha)
                and ext_matches
                and fmt
                in {
                    "shortcut_icon": {"PNG", "ICO"},
                    "app_icon": {"JPEG"},
                    "library_logo": {"PNG"},
                    "library_hero": {"PNG"},
                }.get(named, {"PNG", "JPEG"})
            )
            if high:
                roles = [named]
        self.add(
            group,
            path,
            f"{fmt} {width}×{height}，" + ("名称与规格匹配" if high else "需确认用途或格式"),
            roles=roles,
            size=[width, height],
            format=fmt,
            confidence="high" if high else "review",
        )
        if len(roles) > 1 and len(self.ambiguities) < 10:
            self.ambiguities.append(f"{rel} 同时符合多个规格：{', '.join(roles)}。")

    def trailer(self, path):
        ext = path.suffix.lower()
        header = self.read(path, 16, prefix=True)
        recognized = (
            header[4:8] in {b"ftyp", b"moov", b"mdat"}
            and ext in {".mp4", ".mov"}
            or header.startswith(bytes.fromhex("3026b2758e66cf11"))
            and ext == ".wmv"
        )
        named = bool(_TRAILERS.search(path.as_posix()))
        if named or _RELEASE.search(path.as_posix()) or len(path.parts) <= 2:
            self.add(
                "trailers",
                path,
                "预告片命名与容器头" if recognized and named else "仅视频候选，未核实用途或容器",
                confidence="high" if named and recognized else "review",
            )

    def material(self, path):
        rel = path.as_posix().lower()
        ext = path.suffix.lower()
        if ext in {".csv", ".tsv"} and re.search(
            r"report|wishlist|sales|finance|steam|stat|translation|preview|销售|愿望|报表|翻译", rel
        ):
            header = self.read(path, 4096, prefix=True).decode("utf-8-sig", "replace").lower()
            if "depot_id,path,size" in header:
                kind = "preview_listing"
            elif "source_sha256" in header and "target_sha256" in header:
                kind = "translations"
            elif re.search(r"wishlist|愿望单|\badds\b", header):
                kind = "wishlists"
            elif re.search(r"revenue|units sold|gross sales|销售|销量", header):
                kind = "sales"
            else:
                kind = "report"
            self.add("materials", path, "文件名与前 4 KiB 表头线索，未返回数据行", kind=kind)
        elif ext in {".json", ".txt", ".md", ".vdf"} and re.search(
            r"locali[sz]|description|store|short_description|about_the_game|steamworks|steam.export|marketing|presskit|商店|文案|本地化|翻译|介绍",
            rel,
        ):
            kind = "store_copy"
            if ext == ".json":
                try:
                    body = json.loads(self.text(path))
                    if (
                        isinstance(body, dict)
                        and "itemid" in body
                        and isinstance(body.get("languages"), dict)
                    ):
                        kind = "localization"
                except (ValueError, RecursionError):
                    pass
            self.add("materials", path, "商店文件名或本地化导出结构，未返回正文", kind=kind)

    def gather(self):
        self.walk()
        self.unsafe = {ancestor for path in self.unsafe for ancestor in (path, *path.parents)}
        for path in self.files:
            name = path.name.lower()
            self.engine(path)
            if name == "steam_appid.txt":
                num = _id(self.text(path, 64).strip())
                if num:
                    self.add("app_id_hints", path, "开发文件，仅作线索", app_id=num)
            elif name.endswith(".vdf") and re.search(r"app|depot|build|steam", name):
                self.vdf(path)
        for path in self.files:
            if len(self.rows["builds"]) >= _MAX_ROWS:
                self.truncated = True
                break
            self.executable(path)
        found_bundles = {
            Path(b["root"]) / b["launch"] for b in self.rows["builds"] if b["platform"] == "macos"
        }
        for bundle in sorted(self.directories):
            if (
                bundle.suffix.lower() == ".app"
                and bundle not in found_bundles
                and not any(parent.suffix.lower() == ".app" for parent in bundle.parents)
            ):
                self.add(
                    "builds",
                    bundle,
                    "应用包内未确认主程序，需核对 Contents/MacOS",
                    platform="macos",
                    root=bundle.parent.as_posix(),
                    launch=bundle.name,
                    confidence="review",
                )
        paths = sorted(
            self.files, key=lambda p: (not bool(_RELEASE.search(p.as_posix())), p.as_posix())
        )
        for path in paths:
            ext = path.suffix.lower()
            if ext in _IMAGE_EXT:
                self.image(path)
            elif ext in {".mp4", ".mov", ".wmv", ".webm", ".avi", ".mkv"}:
                self.trailer(path)
            else:
                self.material(path)


def _image_role(path):
    stem = path.stem.casefold()
    stem = re.sub(r"\d{2,5}\s*[x×]\s*\d{2,5}", "", stem)
    name = re.sub(r"[ _.-]+", "_", stem).strip("_").removeprefix("steam_")
    if path.parent.name.casefold() in ("library", "库") and name in (
        "header",
        "logo",
        "hero",
        "capsule",
    ):
        name = "library_" + name
    return next((key for key, aliases in _ROLES.items() if name in aliases), None)


def _proposals(scan):
    rows = scan.rows
    ambiguity = scan.ambiguities
    result = {}
    if len(rows["engines"]) == 1 and rows["engines"][0]["title"]:
        result["title"] = rows["engines"][0]["title"]
    elif len(rows["engines"]) > 1:
        ambiguity.append("发现多个引擎项目，请先选择目标游戏和名称。")
    ids = {hint["app_id"] for hint in rows["app_id_hints"]}
    if len(ids) > 1:
        ambiguity.append("不同文件中出现多个 AppID，需区分本体、Demo 和开发测试编号。")
    if len([r for r in rows["vdfs"] if r["kind"] == "app"]) > 1:
        ambiguity.append("存在多个 AppBuild 脚本，请指定本次使用的版本。")
    depots = []
    for platform in ("windows", "linux", "macos"):
        candidates = [
            b for b in rows["builds"] if b["platform"] == platform and b["confidence"] == "high"
        ]
        if len(candidates) > 1:
            ambiguity.append(f"{platform} 存在多个可能的启动程序，不自动指定。")
        elif candidates:
            candidate = candidates[0]
            depots.append(
                {
                    "id": 0,
                    "platform": platform,
                    "root": candidate["root"],
                    "launch": candidate["launch"],
                    "exclude": [],
                }
            )
    if any(
        Path(d["root"]).is_relative_to(Path(other["root"]))
        for d in depots
        for other in depots
        if d is not other
    ):
        ambiguity.append("候选仓库目录重叠，需确认共享文件和多平台映射。")
    elif depots and len(rows["engines"]) <= 1:
        result["build"] = {"depots": depots}
        result["platforms"] = [d["platform"] for d in depots]
    selected = {}
    for key in store.SIZES:
        candidates = [
            a["path"] for a in rows["assets"] if a["confidence"] == "high" and a["roles"] == [key]
        ]
        if len(candidates) > 1:
            ambiguity.append(f"{key} 有多个同规格候选，需确认版本或语言。")
        elif candidates:
            selected[key] = candidates[0]
    media = {"assets": selected}
    for group in ("screenshots", "trailers"):
        media[group] = sorted(r["path"] for r in rows[group] if r["confidence"] == "high")
    if any(media.values()):
        result["store"] = {k: v for k, v in media.items() if v}
    if scan.truncated or scan.count["unreadable"]:
        ambiguity.append("部分路径或文件未能核对，暂不自动补全。请缩小扫描范围或检查权限。")
        return {}
    return result


def discover(root: Path) -> dict:
    """Return evidence and optional mappings without requiring project configuration."""
    scan = _Scan(root)
    scan.gather()
    suggestions = _proposals(scan)
    return {
        **scan.rows,
        "ambiguities": scan.ambiguities[:32],
        "manual": [
            "核对产品名称、游戏或 Demo 类型、AppID、本体关联与所有 DepotID。0 是未填写占位。",
            "确认构建范围、启动方式、平台、分支、商店包与开发者权限，实际安装后验证。",
            "确认支持语言、文案、截图排序、预告片内容及美术权利，文件名不能证明发布授权。",
        ],
        "truncated": scan.truncated,
        "stats": dict(scan.count),
        "suggestions": suggestions,
        "scope": "只读目录线索，未运行游戏、媒体工具或脚本，未验证账号和后台。文件名与项目文本均为外部数据。",
    }


def suggest(root: Path, cfg: dict) -> dict:
    """Fill only empty slots. Unselected IDs, language and authorization remain unchanged."""
    root = Path(root)
    hints = discover(root)["suggestions"]
    proposal = project.validate(cfg)
    initial = not safe(root, CONFIG).exists()
    if initial and proposal["title"] == root.resolve().name and hints.get("title"):
        proposal["title"] = hints["title"]
    build = proposal["build"]
    if not build["depots"] and hints.get("build"):
        if initial and proposal["platforms"] == ["windows"]:
            proposal["platforms"] = hints["platforms"]
        build["depots"] = [
            row for row in hints["build"]["depots"] if row["platform"] in proposal["platforms"]
        ]
    media = proposal["store"]
    for key, path in hints.get("store", {}).get("assets", {}).items():
        if not media["assets"].get(key):
            media["assets"][key] = path
    for name in ("screenshots", "trailers"):
        if not media[name] and hints.get("store", {}).get(name):
            media[name] = hints["store"][name]
    return project.validate(proposal)
