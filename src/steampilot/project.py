"""Project discovery, local draft planning and optimistic writes."""

from __future__ import annotations

import difflib
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .common import CONFIG, atomic, limited_text, linked, output, pretty, safe


class Section(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Depot(Section):
    id: int = Field(ge=0, le=4294967295)
    platform: Literal["windows", "linux", "macos", "shared"]
    root: str
    launch: str = ""
    exclude: list[str] = Field(default_factory=list)


class Build(Section):
    branch: str = ""
    depots: list[Depot] = Field(default_factory=list)
    demo_forbidden: list[str] = Field(default_factory=list)
    godot_forbidden: list[str] = Field(default_factory=list)
    store_depots: list[int] = Field(default_factory=list)
    dev_depots: list[int] = Field(default_factory=list)
    source_vdf: str = ""
    previous_manifest: str = ""
    preview_listing: str = ""


class Localized(Section):
    short: str = ""
    long: str = ""


class Achievement(Section):
    id: str
    texts: dict[str, dict[str, str]] = Field(default_factory=dict)


class Store(Section):
    primary: str = "schinese"
    languages: list[str] = Field(default_factory=lambda: ["schinese"])
    texts: dict[str, Localized] = Field(default_factory=lambda: {"schinese": Localized()})
    tags: list[str] = Field(default_factory=list)
    features: list[str] = Field(default_factory=list)
    full_only: list[str] = Field(default_factory=list)
    assets: dict[str, str] = Field(default_factory=dict)
    screenshots: list[str] = Field(default_factory=list)
    trailers: list[str] = Field(default_factory=list)
    achievements: list[Achievement] = Field(default_factory=list)
    translation_hashes: dict[str, dict[str, str]] = Field(default_factory=dict)
    pitch: str = ""
    separate_demo_page: bool = True


class Project(Section):
    sample: bool = False
    title: str = Field(min_length=1, max_length=160)
    app_id: int = Field(default=0, ge=0, le=4294967295)
    base_app_id: int = Field(default=0, ge=0, le=4294967295)
    kind: Literal["game", "demo"] = "game"
    platforms: list[Literal["windows", "linux", "macos"]] = Field(
        default_factory=lambda: ["windows"]
    )
    game_languages: list[str] = Field(default_factory=lambda: ["schinese"])
    release_date: str = ""
    store: Store = Field(default_factory=Store)
    build: Build = Field(default_factory=Build)
    confirmed: list[str] = Field(default_factory=list)
    notes: str = ""


def reject_credentials(data: Any, depth: int = 0) -> None:
    if depth > 24:
        raise ValueError("配置嵌套层数过多")
    if isinstance(data, dict):
        for k, v in data.items():
            token = re.sub(r"[^a-z]", "", k.lower())
            if token.endswith(
                (
                    "authorization",
                    "password",
                    "passphrase",
                    "passwd",
                    "token",
                    "apikey",
                    "secret",
                    "privatekey",
                    "cookie",
                    "sessionid",
                    "steamguard",
                    "webapikey",
                    "steampublisherkey",
                    "publisherkey",
                    "accesskey",
                    "accesstoken",
                    "refreshtoken",
                    "clientsecret",
                    "authkey",
                )
            ):
                raise ValueError("项目不能包含账号凭据，请移除敏感字段")
            reject_credentials(v, depth + 1)
    if isinstance(data, list):
        for v in data:
            reject_credentials(v, depth + 1)


def validate(data: dict) -> dict:
    reject_credentials(data)
    try:
        cfg = Project.model_validate(data).model_dump()
    except ValidationError as e:
        err = e.errors(include_input=False, include_url=False)[0]
        raise ValueError(f"配置项 {'.'.join(map(str, err['loc']))} 无效 · {err['msg']}") from None
    if not cfg["title"].strip():
        raise ValueError("标题不能为空")
    if cfg["release_date"]:
        date.fromisoformat(cfg["release_date"])
    if cfg["store"]["primary"] not in cfg["store"]["languages"]:
        raise ValueError("商店语言需要包含主语言")
    if not cfg["platforms"] or len(set(cfg["platforms"])) != len(cfg["platforms"]):
        raise ValueError("请选择不重复的目标平台")
    for lang in [
        cfg["store"]["primary"],
        *cfg["game_languages"],
        *cfg["store"]["languages"],
        *cfg["store"]["texts"],
    ]:
        if not re.fullmatch("[a-z][a-z0-9_-]{0,39}", lang):
            raise ValueError("语言请用 Steam 代码，例如 schinese 或 english")
    if len(pretty(cfg).encode()) > 2_000_000:
        raise ValueError("项目配置最大 2 MB")
    return cfg


def parse(data: str) -> dict:
    def no_dupes(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("JSON 中存在同名字段")
            obj[key] = value
        return obj

    try:
        return validate(json.loads(data, object_pairs_hook=no_dupes))
    except (json.JSONDecodeError, RecursionError) as e:
        raise ValueError(f"JSON 格式无效，检查第 {getattr(e, 'lineno', 1)} 行") from None


def read(root: Path) -> dict:
    path = safe(root, CONFIG)
    if not path.is_file():
        raise ValueError("缺少 steam-pilot.json，请先运行 init")
    return parse(limited_text(path))


def revision(cfg: dict) -> str:
    return sha256(pretty(cfg).encode()).hexdigest()


@contextmanager
def lock(root: Path):
    marker = output(root, "edit.lock")
    try:
        fh = marker.open("x")
    except FileExistsError:
        raise ValueError("其他窗口正在保存。若程序已退出，请检查 .steampilot/edit.lock") from None
    try:
        with fh:
            fh.write(str(os.getpid()))
            yield
    finally:
        marker.unlink(missing_ok=True)


def scan(root: Path) -> dict:
    """Inspect known engine markers. Never import or execute game code."""
    engines = []
    hints = []
    launchers = []
    skip = {
        ".git",
        ".steampilot",
        ".venv",
        "node_modules",
        "library",
        "intermediate",
        "obj",
        "deriveddatacache",
        ".godot",
        "temp",
        "saved",
        "__pycache__",
    }
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        if count >= 25000:
            break
        dirs[:] = sorted(
            d
            for d in dirs
            if d.lower() not in skip
            and not d.startswith(".")
            and not linked(here / d)
            and len(here.relative_to(root).parts) < 6
        )
        launchers += [
            str((here / d).relative_to(root).as_posix()) for d in dirs if d.endswith(".app")
        ]
        for name in sorted(files):
            count += 1
            if count > 25000:
                break
            path = here / name
            if linked(path) or not path.is_file() or path.stat().st_nlink > 1:
                continue
            rel = path.relative_to(root).as_posix()
            try:
                if name.endswith(".uproject"):
                    engine = ""
                    try:
                        engine = str(
                            json.loads(limited_text(path, 400000)).get("EngineAssociation", "")
                        )
                    except (ValueError, AttributeError):
                        pass
                    engines.append(
                        {
                            "engine": "Unreal Engine",
                            "version": engine,
                            "file": rel,
                            "title": path.stem,
                        }
                    )
                elif name == "project.godot":
                    title = re.search(
                        r'(?m)^config/name\s*=\s*"([^"\n]+)"', limited_text(path, 400000)
                    )
                    engines.append(
                        {
                            "engine": "Godot",
                            "version": "",
                            "file": rel,
                            "title": title[1] if title else here.name,
                        }
                    )
                elif name == "ProjectVersion.txt" and here.name == "ProjectSettings":
                    version = re.search(r"m_EditorVersion:\s*([^\s]+)", limited_text(path, 5000))
                    title = here.parent.name
                    settings = here / "ProjectSettings.asset"
                    if (
                        not linked(settings)
                        and settings.is_file()
                        and settings.stat().st_nlink == 1
                    ):
                        product = re.search(
                            r"(?m)^\s*productName:\s*(.+)$", limited_text(settings, 500000)
                        )
                        if product:
                            title = product[1].strip()
                    engines.append(
                        {
                            "engine": "Unity",
                            "version": version[1] if version else "",
                            "file": rel,
                            "title": title,
                        }
                    )
                elif name == "steam_appid.txt":
                    num = limited_text(path, 100).strip()
                    if num.isdigit() and num.isascii() and len(num) <= 10:
                        hints.append({"file": rel, "app_id": int(num)})
                elif name.lower().endswith((".exe", ".x86_64", ".appimage")):
                    launchers.append(rel)
            except (OSError, ValueError):
                continue
    return {
        "engines": engines[:50],
        "app_ids": hints[:100],
        "launchers": launchers[:100],
        "truncated": count >= 25000
        or len(launchers) > 100
        or len(engines) > 50
        or len(hints) > 100,
    }


def initialize(root: Path, title: str = "", app_id: int = 0, kind: str = "game") -> dict:
    info = scan(root)
    guess = info["engines"][0]["title"] if info["engines"] else root.name
    cfg = validate({"title": title or guess or "Untitled", "app_id": app_id, "kind": kind})
    with lock(root):
        path = safe(root, CONFIG)
        if path.exists():
            raise ValueError("配置已存在，未覆盖")
        atomic(path, pretty(cfg))
    return {"path": CONFIG, "revision": revision(cfg), "discovery": info}


def propose(root: Path, cfg: dict) -> dict:
    old = read(root)
    new = validate(cfg)
    diff = list(
        difflib.unified_diff(
            pretty(old).splitlines(),
            pretty(new).splitlines(),
            fromfile="current",
            tofile="draft",
            lineterm="",
        )
    )
    return {
        "base": revision(old),
        "revision": revision(new),
        "diff": "\n".join(diff),
        "config": new,
    }


def save(root: Path, cfg: dict, base: str) -> dict:
    new = validate(cfg)
    with lock(root):
        old = read(root)
        if revision(old) != base:
            raise ValueError("配置已变更，请刷新并对比后重试")
        if old == new:
            return {"revision": base, "changed": False}
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = f"history/{stamp}-{time.time_ns()}-{base[:8]}.json"
        atomic(output(root, backup), pretty(old))
        atomic(safe(root, CONFIG), pretty(new))
    return {"revision": revision(new), "backup": ".steampilot/" + backup, "changed": True}


def history(root: Path) -> list[str]:
    folder = safe(root, ".steampilot/history")
    if not folder.is_dir():
        return []
    return sorted(
        [p.name for p in folder.glob("*.json") if p.is_file() and not p.is_symlink()], reverse=True
    )[:60]


def historic(root: Path, name: str) -> dict:
    if name not in history(root):
        raise ValueError("未找到快照")
    return parse(limited_text(safe(root, ".steampilot/history/" + name)))
