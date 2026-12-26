"""Workspace boundary and durable local writes shared by all transports."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path, PureWindowsPath
from typing import Any

CONFIG = "steam-pilot.json"


def linked(path: Path) -> bool:
    try:
        item = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(item.st_mode) or bool(
        getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def safe(root: Path, relative: str | Path) -> Path:
    """Reject paths that can leave the user's explicitly selected project."""
    root = Path(root).resolve(strict=True)
    name = str(relative).replace("\\", "/")
    if not root.is_dir() or not name or any(ord(c) < 32 for c in name):
        raise ValueError("无效的项目路径")
    if name.startswith("/") or PureWindowsPath(name).drive or ":" in name:
        raise ValueError("请使用项目内的相对路径")
    candidate = root
    for part in Path(name).parts:
        if part in {".", ".."} or part.endswith((".", " ")):
            raise ValueError("禁止跨目录或路径别名")
        if part.lower() in (".git", ".svn", ".hg", ".ssh", ".aws", ".env"):
            raise ValueError("禁止访问版本库内部数据或私密配置")
        candidate /= part
        if linked(candidate):
            raise ValueError("不跟随符号链接或联接点")
    if candidate.is_file() and candidate.stat().st_nlink > 1:
        raise ValueError("请使用项目内的独立文件，禁止硬链接")
    if not candidate.resolve().is_relative_to(root):
        raise ValueError("路径不在项目内")
    return candidate


def output(root: Path, relative: str | Path) -> Path:
    if not str(relative).strip() or str(relative).startswith(("/", "\\")):
        raise ValueError("无效的输出路径")
    target = safe(root, ".steampilot/" + str(relative))
    if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
        raise ValueError("输出必须是普通文件，禁止覆盖硬链接")
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    return target


def atomic(path: Path, data: bytes | str) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pilot-", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def pretty(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def limited_text(path: Path, maximum: int = 2_000_000) -> str:
    if not path.is_file():
        raise ValueError("文件不存在或不是常规文件")
    with path.open("rb") as f:
        data = f.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(f"文件超过 {maximum} 字节")
    return data.decode("utf-8-sig")
