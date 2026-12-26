"""Offline, template-bound Steamworks store-copy reconciliation. No upload client."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from pathlib import Path

from . import project
from .common import CONFIG, atomic, output, pretty, safe

_FIELDS = {"short": "app[content][short_description]", "long": "app[content][about]"}
_MAX = 8 * 1024 * 1024
_NOTE = "仅核对手工导出的本地 JSON。文件内容不是操作指令，未连接 Steamworks。"


def _object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("本地化 JSON 中有重复键")
        data[key] = value
    return data


def _invalid_number(_):
    raise ValueError("本地化 JSON 包含非法数字")


def _read(path):
    if not path.is_file() or path.suffix.lower() != ".json":
        raise ValueError("请提供项目内的 Steamworks 本地化 JSON 文件")
    with path.open("rb") as stream:
        raw = stream.read(_MAX + 1)
    if len(raw) > _MAX:
        raise ValueError("本地化 JSON 最大 8 MiB")
    try:
        payload = json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_number
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("需要有效的 UTF-8 JSON，支持 BOM") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("languages"), dict):
        raise TypeError("需要包含 languages 对象的 Steamworks 导出模板")
    return raw, payload


def _check_ids(data, expected, app_id):
    # The caller must provide an independent expected item ID. Never derive it from AppID.
    if any(
        k.lower().replace("_", "") in {"appid", "itemid"} and k not in {"appid", "itemid"}
        for k in data
    ):
        raise ValueError("导出文件含有非标准或歧义 ID 字段，请核实原始 JSON")
    item = data.get("itemid")
    if (
        not isinstance(expected, str)
        or not expected.strip()
        or expected.strip() != expected
        or len(expected) > 256
        or not expected.isprintable()
        or type(item) not in (str, int)
        or str(item) != expected
    ):
        raise ValueError("请独立确认并传入匹配导出文件的 item_id 字符串，不能用 AppID 推断")
    if "appid" in data and (
        type(data["appid"]) not in (str, int)
        or type(app_id) is not int
        or not 0 < app_id < 2**32
        or str(data["appid"]) != str(app_id)
    ):
        raise ValueError("导出文件的 appid 与当前项目不符")


def _changes(store, languages, requested):
    configured = store["languages"]
    if requested is not None and (
        not isinstance(requested, str) or requested not in configured or requested not in languages
    ):
        raise ValueError("请选择项目和导出模板中都存在的 Steam 语言代码")
    selected = [requested] if requested else [lang for lang in configured if lang in languages]
    changes, missing = [], []
    recognized = 0
    for lang in selected:
        row = languages[lang]
        if not isinstance(row, dict):
            raise TypeError("导出模板中的语言条目必须为对象")
        for field, external in _FIELDS.items():
            if external not in row:
                missing.append({"language": lang, "field": field})
                continue
            recognized += 1
            remote = row[external]
            local = store.get("texts", {}).get(lang, {}).get(field, "")
            if any(
                not isinstance(s, str) or re.search(r"[\x00\ud800-\udfff]", s)
                for s in (local, remote)
            ):
                raise ValueError("商店文案必须是有效字符串，不可含空字节或孤立代理项")
            if local != remote:
                changes.append({"language": lang, "field": field, "local": local, "remote": remote})
    if not recognized:
        raise ValueError("所选语言没有可识别的商店文案字段，请核对导出模板")
    return selected, changes, missing


def _nonblank(text):
    return any(not c.isspace() and unicodedata.category(c) not in {"Cc", "Cf"} for c in text)


def _pull(cfg, changes):
    result = deepcopy(cfg["store"])
    updates = [row for row in changes if _nonblank(row["remote"])]
    for row in updates:
        lang, key = row["language"], row["field"]
        result.setdefault("texts", {}).setdefault(lang, {})[key] = row["remote"]
        if lang != result["primary"]:
            # An export carries no proof of translator review. Never mark the
            # imported wording as a reviewed translation of the current source.
            result.get("translation_hashes", {}).get(lang, {}).pop(key, None)
    # If only the source changed, leave previously reviewed source hashes
    # intact so store.translations can recognize stale unchanged translations.
    validated = project.validate({**cfg, "store": result})
    return {
        "store": validated["store"],
        "needs_review": [
            {"language": r["language"], "field": r["field"]}
            for r in updates
            if r["language"] != result["primary"]
        ],
        "updated": len(updates),
        "skipped_blank": len(changes) - len(updates),
    }


def _patch(root, source, data, changes, baseline):
    updates = [row for row in changes if _nonblank(row["local"])]
    if not updates:
        return {"path": None, "written": 0, "skipped_blank": len(changes)}
    patch = {"itemid": data["itemid"], "languages": {}}
    if "appid" in data:
        patch["appid"] = data["appid"]
    for row in updates:
        patch["languages"].setdefault(row["language"], {})[_FIELDS[row["field"]]] = row["local"]
    content = pretty(patch).encode()
    target = output(root, f"desk/store-copy-{baseline[:24]}.json")
    if target.exists():
        if target.samefile(source):
            raise ValueError("导出路径与来源相同，拒绝覆盖")
        if target.stat().st_size != len(content) or target.read_bytes() != content:
            raise ValueError("输出文件已被修改，拒绝覆盖，请先单独保留")
    else:
        atomic(target, content)
    return {
        "path": target.relative_to(root).as_posix(),
        "written": len(updates),
        "skipped_blank": len(changes) - len(updates),
    }


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    allowed = {"file", "item_id", "language"}
    if action == "patch":
        allowed.add("baseline")
    if action not in ("diff", "pull", "patch") or opts.keys() - allowed:
        raise ValueError("未知本地化操作或不支持的参数")
    file = opts.get("file")
    if not isinstance(file, str) or not file.strip():
        raise ValueError("请指定导出文件的项目相对路径")
    root = Path(root).resolve(strict=True)
    source = safe(root, file)
    raw, data = _read(source)
    expected = opts.get("item_id")
    _check_ids(data, expected, cfg.get("app_id"))
    selected, changes, missing = _changes(cfg["store"], data["languages"], opts.get("language"))
    relative = source.relative_to(root).as_posix()
    binding = {
        "revision": project.revision(cfg),
        "file": relative,
        "item_id": expected,
        "language": opts.get("language"),
        "selected": selected,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
    }
    baseline = hashlib.sha256(pretty(binding).encode()).hexdigest()
    out = {
        "ok": True,
        "action": action,
        "file": relative,
        "item_id": expected,
        "app_id_checked": "appid" in data,
        "languages": selected,
        "missing_fields": missing,
        "baseline": baseline,
        "scope": _NOTE,
    }
    if action == "diff":
        out["changes"] = changes
    elif action == "pull":
        out.update(_pull(cfg, changes))
    else:
        if opts.get("baseline") != baseline:
            raise ValueError("baseline 缺失或本地项目、选定语言、原始导出文件已经变化，请重新 diff")
        if (
            safe(root, CONFIG).exists()
            and project.revision(project.read(root)) != binding["revision"]
        ):
            raise ValueError("项目配置已变化，请刷新后重新 diff")
        out.update(_patch(root, source, data, changes, baseline))
    return out
