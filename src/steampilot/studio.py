"""Local handoff and per-field review receipts. No browser, network or session access."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import project
from .common import atomic, limited_text, output, pretty, safe

# Keep these limits aligned with extension/core.mjs.
_COPY_ONLY_IDS = {0, 480, 999900, 999901, 999902}
_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\ud800-\udfff]")
_DRAFT = "desk/steamworks-draft.json"


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    format: Literal["steampilot.receipt.v1"]
    app_id: int
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    field: Literal["long", "short"]
    language: str
    matches: bool
    checked_at: str = Field(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$"
    )
    mode: Literal["checked", "filled"]


def _bundle(cfg, language=None):
    store = cfg["store"]
    langs = store["languages"]
    if language is not None and language not in langs:
        raise ValueError("导出语言须在商店语言列表中")
    selected = [language] if language else list(dict.fromkeys(langs))
    return {
        "format": "steampilot.store.v1",
        "sample": cfg["sample"],
        "app_id": cfg["app_id"],
        "title": cfg["title"],
        "revision": project.revision(cfg),
        "primary": language or store["primary"],
        "texts": {
            lang: {k: store["texts"].get(lang, {}).get(k, "") for k in ("short", "long")}
            for lang in selected
        },
    }


def _check_text(value, limit=100_000):
    # JavaScript String.length counts UTF-16 code units, including two per emoji.
    if _UNSAFE.search(value) or len(value.encode("utf-16-le")) > 2 * limit:
        raise ValueError(f"文案包含不支持的控制符，或长度超过 {limit} 个 UTF-16 单元")


def _export(root, cfg, language):
    if cfg["app_id"] in _COPY_ONLY_IDS and not cfg["sample"]:
        raise ValueError("请先填写自己的 Steam AppID")
    bundle = _bundle(cfg, language)
    _check_text(bundle["title"], 320)
    if len(bundle["texts"]) > 64:
        raise ValueError("交接包最多支持 64 种语言，请按语言导出")
    seen = False
    for row in bundle["texts"].values():
        for value in row.values():
            _check_text(value)
            seen = seen or bool(value.strip())
    if not seen:
        raise ValueError("没有可导出的商店文案")
    data = pretty(bundle).encode("utf-8")
    if len(data) > 2_000_000:
        raise ValueError("交接包超过 2 MB，请按语言导出")
    target = output(root, _DRAFT)
    atomic(target, data)
    return {
        "path": ".steampilot/" + _DRAFT,
        "app_id": cfg["app_id"],
        "sample": cfg["sample"],
        "languages": list(bundle["texts"]),
        "revision": bundle["revision"],
        "note": "仅把这个文件交给扩展。交接文件包含未公开文案，导出不会写入 Steam。",
    }


def _validate(cfg, raw, *, current):
    try:
        r = Receipt.model_validate(raw)
        t = datetime.fromisoformat(r.checked_at)
        if not t.tzinfo or t > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError
    except (ValidationError, ValueError, TypeError):
        raise ValueError("回执无效，请使用扩展导出的原始文件") from None
    if cfg["sample"] or cfg["app_id"] in _COPY_ONLY_IDS or r.app_id != cfg["app_id"]:
        raise ValueError("本项目不是对应的真实 Steam 应用")
    if r.language not in cfg["store"]["languages"]:
        raise ValueError("回执语言不属于当前项目")
    if current:
        if r.revision != project.revision(cfg):
            raise ValueError("配置版本不同，请重新导出并核对")
        value = cfg["store"]["texts"].get(r.language, {}).get(r.field, "")
        _check_text(value)
        if not value.strip():
            raise ValueError("对应草稿为空，不能记录核对结果")
    return r


def _filename(cfg, lang, field):
    return f"desk/receipts/{cfg['app_id']}/{lang}-{field}.json"


def _unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("回执含同名字段")
    return dict(items)


def _read_receipt(cfg, path, lang, field):
    try:
        raw = json.loads(limited_text(path, 4096), object_pairs_hook=_unique)
        r = _validate(cfg, raw, current=False)
        if r.language != lang or r.field != field:
            raise ValueError
        return r
    except (ValueError, RecursionError):
        raise ValueError("旧回执无效或与文件位置不符，请先另存核实") from None


def _record(root, cfg, raw):
    with project.lock(root):
        if project.read(root) != cfg:
            raise ValueError("项目已变更，请重新核对")
        r = _validate(cfg, raw, current=True)
        target = output(root, _filename(cfg, r.language, r.field))
        prior = _read_receipt(cfg, target, r.language, r.field) if target.exists() else None
        if prior != r:
            if prior and datetime.fromisoformat(prior.checked_at) >= datetime.fromisoformat(
                r.checked_at
            ):
                raise ValueError("已有更新或同一时间的不同回执，不覆盖")
            atomic(target, pretty(r.model_dump()))
    return {
        "ok": True,
        "record": r.model_dump(),
        "note": "仅记录用户提供的表单回执，未验证保存或发布。",
    }


def _status(root, cfg):
    bundle = _bundle(cfg)
    app = cfg["app_id"]
    eligible = app not in _COPY_ONLY_IDS and not cfg["sample"]
    rows = []
    for lang, texts in bundle["texts"].items():
        for key, text in texts.items():
            data = {
                "language": lang,
                "field": key,
                "length": len(text),
                "status": "unchecked" if text.strip() else "empty",
            }
            if eligible and text.strip():
                try:
                    path = safe(root, ".steampilot/" + _filename(cfg, lang, key))
                    if path.is_file():
                        r = _read_receipt(cfg, path, lang, key)
                        data.update(checked_at=r.checked_at, mode=r.mode)
                        data["status"] = (
                            "stale"
                            if r.revision != bundle["revision"]
                            else ("match" if r.matches else "different")
                        )
                except (ValueError, OSError):
                    data["status"] = "invalid"
            rows.append(data)
    links = {}
    if eligible:
        for name, path in {
            "应用主页": f"apps/landing/{app}",
            "商店页编辑": f"admin/game/editbyappid/{app}",
            "内容仓库": f"apps/depots/{app}",
            "版本与分支": f"apps/builds/{app}",
            "成就管理": f"apps/achievements/{app}",
        }.items():
            links[name] = "https://partner.steamgames.com/" + path
    return {
        "app_id": app,
        "sample": cfg["sample"],
        "revision": bundle["revision"],
        "fields": rows,
        "links": links,
        "scope": "回执是本地记录，未签名，不能证明 Steamworks 已保存或内容已发布。修改配置后请重新核对。",
    }


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    if action == "status":
        return _status(root, cfg)
    if action == "export":
        return _export(root, cfg, opts.get("language"))
    if action == "receipt":
        raw = opts.get("receipt")
        if not isinstance(raw, dict):
            raise ValueError("请提供 JSON 回执对象")
        return _record(root, cfg, raw)
    raise ValueError("未知交接操作")
