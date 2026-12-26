"""Host-selected SteamCMD. Only an independent operator flow may call apply()."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import pipe, project
from .common import linked, pretty, safe

_TTL = 600


@dataclass(frozen=True)
class _Ticket:
    expires: float
    revision: str
    operation: str
    confirmation: str
    approval: str
    project_root: Path
    manifest_path: str
    manifest_hash: bytes


def _file_id(binary):
    try:
        info = binary.stat()
    except OSError:
        raise ValueError("请重新选择受信任的 SteamCMD 可执行文件") from None
    if info.st_nlink != 1 or linked(binary):
        raise ValueError("不能使用符号链接、联接点或硬链接作为 SteamCMD")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class Builder:
    binary: Path = field(repr=False)
    account: str = field(repr=False)
    app_id: int
    _root: Path | None = field(default=None, init=False, repr=False)
    _binary_id: tuple = field(init=False, repr=False)
    _tickets: dict[str, _Ticket] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _guard: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def __post_init__(self):
        object.__setattr__(self, "_binary_id", _file_id(Path(self.binary)))

    @classmethod
    def configured(cls, root: Path) -> Builder:
        raw = os.environ.get("STEAMPILOT_APP_ID", "")
        if not re.fullmatch("[1-9][0-9]{0,9}", raw):
            raise ValueError("构建操作需要 STEAMPILOT_APP_ID")
        return cls.choose(
            root,
            int(raw),
            os.environ.get("STEAMPILOT_STEAMCMD", ""),
            os.environ.get("STEAMPILOT_ACCOUNT", ""),
        )

    @classmethod
    def choose(cls, root, app, path, account):
        root = Path(root).resolve(strict=True)
        cfg = project.read(root)
        if cfg["sample"] or type(app) is not int or app in (0, 480) or cfg["app_id"] != app:
            raise ValueError("构建账号须绑定当前正式项目的 AppID，不能连接演示项目")
        exe = pipe._program(root, path, account)
        builder = cls(exe, account, app)
        object.__setattr__(builder, "_root", root)
        return builder

    def _check(self, cfg):
        if (
            cfg["sample"]
            or type(self.app_id) is not int
            or cfg["app_id"] != self.app_id
            or self.app_id in (0, 480)
        ):
            raise ValueError("构建工具授权与当前项目不符")

    def _verify_host(self, root, cfg):
        self._check(cfg)
        if self._root is not None and root != self._root:
            raise ValueError("构建工具仅授权给启动时选定的项目目录")
        if project.read(root) != cfg:
            raise ValueError("授权后配置有变化，请重新预览")
        exe = pipe._program(root, self.binary, self.account)
        if exe != Path(self.binary) or _file_id(exe) != self._binary_id:
            raise ValueError("SteamCMD 已替换或更新，请重新选择并授权")

    def prepare(self, root, cfg, operation):
        self._check(cfg)
        if operation not in ("preview", "upload"):
            raise ValueError("只接受 preview 或 upload")
        root = Path(root).resolve(strict=True)
        with self._guard:
            # A replacement preview invalidates the prior one even if its own audit fails.
            self._tickets.clear()
            self._verify_host(root, cfg)
            with project.lock(root):
                summary = pipe.run(root, cfg, "manifest")
                if not summary["ok"]:
                    return summary
                self._verify_host(root, cfg)
            digest = summary["digest"]
            branch = summary["branch"] if operation == "upload" else ""
            token = secrets.token_hex(4).upper()
            confirmation = f"{operation.upper()}:{self.app_id}:{branch or '-'}:{token}"
            self._tickets[token] = _Ticket(
                time.monotonic() + _TTL,
                project.revision(cfg),
                operation,
                confirmation,
                digest if operation == "preview" else summary["upload_confirmation"],
                root,
                summary["path"],
                hashlib.sha256(pretty(summary["manifest"]).encode()).digest(),
            )
        return {
            "ok": True,
            "operation": operation,
            "app_id": self.app_id,
            "branch": branch,
            "file_count": summary["file_count"],
            "bytes": summary["bytes"],
            "digest": digest,
            "path": summary["path"],
            "issues": summary["issues"],
            "confirmation": confirmation,
            "ticket": token,
            "expires_in": _TTL,
            "effect": "联网运行 SteamCMD 预览，不上传。"
            if operation == "preview"
            else (
                "真实上传并请求立即更新测试分支 " + branch
                if branch
                else "真实上传，不主动设置分支。"
            ),
        }

    def apply(self, root, cfg, ticket, confirm):
        # Consume before validation so a failed/ambiguous operation cannot be retried.
        with self._guard:
            entry = self._tickets.pop(ticket, None) if isinstance(ticket, str) else None
        if not entry or time.monotonic() >= entry.expires:
            raise ValueError("操作已过期或已使用，请重新预览。若上次结果未知，先去后台核对。")
        self._check(cfg)
        root = Path(root).resolve(strict=True)
        if (
            root != entry.project_root
            or confirm != entry.confirmation
            or project.revision(cfg) != entry.revision
        ):
            raise ValueError("确认内容不符或配置已变动，操作已取消")
        with project.lock(root):
            self._verify_host(root, cfg)
            visible = safe(root, entry.manifest_path)
            if not visible.is_file():
                raise ValueError("审阅清单已丢失，请重新预览")
            with visible.open("rb") as f:
                if hashlib.file_digest(f, "sha256").digest() != entry.manifest_hash:
                    raise ValueError("审阅清单已改变，请重新预览")
            if time.monotonic() >= entry.expires:
                raise ValueError("操作已过期，请重新预览")
            return pipe.run(
                root,
                cfg,
                entry.operation,
                steamcmd=str(self.binary),
                account=self.account,
                confirm=entry.approval,
            )
