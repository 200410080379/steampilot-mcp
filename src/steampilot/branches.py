"""Named Steam beta deployments. Private project directory, one recorded attempt per plan.

A plan digest detects accidental edits. It is not an operator credential.
Only an authorized controller can expose apply. Never accept a Steam API
endpoint, raw request, credentials or a sandbox switch through operation options.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import partner, project
from .common import atomic, limited_text, output, pretty, safe

_TTL = timedelta(minutes=15)
_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}")
_PLAN_ID = re.compile(r"[sl]-[0-9]{20}-[a-f0-9]{20}")
_SAMPLE_BUILDS = (1002, 1001, 1000)
_MAX_ID = 2**32 - 1
_PROVIDER_ERRORS = (
    ValueError,
    TypeError,
    OSError,
    RuntimeError,
    KeyError,
    AttributeError,
    OverflowError,
)
_AMBIGUOUS = object()


def _now():
    return datetime.now(UTC)


def _stamp(dt):
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _valid_id(value):
    return type(value) is int and 0 < value <= _MAX_ID


def _number(value, bits=32):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value):
        value = int(value)
    return value if type(value) is int and 0 < value < 2**bits else None


def _name(value):
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


def _beta(value):
    return _name(value) and value.lower() not in {"public", "default"}


def _field(item, *keys):
    """Match case/underscore variants. Conflicting aliases are not evidence."""
    values = [
        v for k, v in item.items() if isinstance(k, str) and k.replace("_", "").lower() in keys
    ]
    if not values:
        return None
    return (
        values[0]
        if all(type(v) is type(values[0]) and v == values[0] for v in values)
        else _AMBIGUOUS
    )


def _entries(value):
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, list):
        return [(None, row) for row in value]
    return []


def _extract(payload, kind):
    fields = {
        "builds": ("builds",),
        "branches": ("betas", "branches"),
        "depots": ("depots", "depotversions"),
    }
    data = _field(payload, *fields[kind])
    if data is None:
        data = _field(payload, "items")
    return _entries(data)


def _builds(raw):
    ids = set()
    for key, row in _extract(raw, "builds"):
        if not isinstance(row, dict):
            continue
        value = _field(row, "buildid")
        # Numeric keys are evidence only when the response omits an explicit ID.
        num = _number(value) if value is not None else _number(key)
        if num is not None:
            ids.add(num)
    return [{"build_id": num} for num in sorted(ids, reverse=True)]


def _branches(raw):
    candidates = {}
    for key, row in _extract(raw, "branches"):
        if isinstance(row, str) and key is None:
            row = {"name": row}
        if not isinstance(row, dict):
            continue
        name = _field(row, "betaname", "betakey", "branch", "branchname", "name")
        if name is None and key is not None and not str(key).isdigit():
            name = key
        if not _name(name):
            continue
        num = _number(_field(row, "buildid", "livebuildid", "currentbuildid"))
        if key and not str(key).isdigit() and key != name:
            num = None
        folded = name.casefold()
        # Do not pick the last row when the response contains duplicate/case aliases.
        if folded in candidates:
            num = None
        candidates[folded] = {
            "branch": name,
            "build_id": num,
            "manageable": _beta(name) and num is not None,
        }
    return [candidates[k] for k in sorted(candidates)]


def _depots(raw):
    rows = set()
    for key, row in _extract(raw, "depots"):
        if not isinstance(row, dict):
            continue
        dep = _number(_field(row, "depotid")) or _number(key)
        if dep is None:
            continue
        values = _entries(_field(row, "manifests", "versions"))
        if not values:
            values = [(None, row)]
        for tag, value in values:
            item = value if isinstance(value, dict) else {}
            name = _field(item, "branch", "betakey", "betaname", "branchname") or tag
            gid = _field(item, "manifestid", "gid", "manifest") if item else value
            rows.add((dep, name if _name(name) else "", str(_number(gid, 64) or "")))
    return [
        {"depot_id": dep, "branch": name or None, "manifest_id": gid or None}
        for dep, name, gid in sorted(rows)
    ]


def _scope(cfg):
    app = cfg.get("app_id")
    if not _valid_id(app):
        raise ValueError("需要有效的 AppID")
    if cfg.get("sample") is True:
        return "sample", app
    if cfg.get("sample", False) is not False:
        raise ValueError("项目模式无效")
    if app == 480:
        raise ValueError("不能管理 Spacewar 示例分支")
    if os.getenv("STEAMPILOT_APP_ID") != str(app) or os.getenv("STEAMPILOT_SERVER") != "1":
        raise ValueError("需要开启安全服务端，并将 STEAMPILOT_APP_ID 绑定到当前应用")
    return "live", app


def _base(mode, app):
    return f"branches/{mode}/{app}"


def _file(root, mode, app, relative):
    return safe(root, f".steampilot/{_base(mode, app)}/{relative}")


def _sandbox(root, app, kind):
    """This provider has no network path. Persist only the synthetic qa build."""
    if kind == "builds":
        return [{"build_id": num} for num in _SAMPLE_BUILDS]
    path = _file(root, "sample", app, "qa.txt")
    current = _number(limited_text(path, 32)) if path.exists() else 1001
    if current not in _SAMPLE_BUILDS:
        raise ValueError("沙盒版本记录无效，已停止模拟")
    if kind == "branches":
        return [
            {"branch": "public", "build_id": 1000, "manageable": False},
            {"branch": "qa", "build_id": current, "manageable": True},
        ]
    return [{"depot_id": 999902, "manifest_id": str(800000 + current), "branch": "qa"}]


def _read(root, cfg, kind):
    mode, app = _scope(cfg)
    if mode == "sample":
        return _sandbox(root, app, kind)
    try:
        opts = {"count": 100} if kind == "builds" else {}
        answer = partner.run(root, {"app_id": app, "sample": False}, kind, **opts)
        raw = answer.get("response")
        if answer.get("app_id", app) != app or not isinstance(raw, dict):
            return []
        if raw.get("result", 1) not in (1, "1") or raw.get("success") is False:
            return []
        for item in [raw, *(row for _, row in _extract(raw, kind) if isinstance(row, dict))]:
            response_app = _field(item, "appid")
            if response_app is not None and _number(response_app) != app:
                return []
        return {"builds": _builds, "branches": _branches, "depots": _depots}[kind](raw)
    except _PROVIDER_ERRORS:
        # Never copy a remote error body, branch description or account info to reports.
        return []


def _status(root, cfg):
    mode, app = _scope(cfg)
    names = {"builds": "构建", "branches": "分支", "depots": "内容仓库"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {k: pool.submit(_read, root, cfg, k) for k in names}
        data = {k: job.result() for k, job in jobs.items()}
    warnings = [
        f"{label}无可用记录，可能为空、没有权限、格式未知或请求失败。"
        for k, label in names.items()
        if not data[k]
    ]
    if any(row["build_id"] is None for row in data["branches"]):
        warnings.append("部分分支缺少唯一的当前 BuildID，不能据最新构建推测。")
    if mode == "sample":
        scope = "仅演练，所有版本和内容仓库均为本地虚构数据。"
    else:
        scope = "构建至多读取 100 条，分支以明确返回的当前 BuildID 为准。三次读取不是原子快照。"
    available = any(data.values())
    return {
        "mode": mode,
        "app_id": app,
        "ok": available,
        "fetched_at": _stamp(_now()),
        "status": ("partial" if warnings else "ready") if available else "unavailable",
        "warnings": warnings,
        "scope": scope,
        **data,
    }


def _current(rows, branch):
    return next((r["build_id"] for r in rows if r["branch"] == branch and r["manageable"]), None)


def _preflight(root, cfg, branch, build_id):
    if not _beta(branch) or not _valid_id(build_id):
        raise ValueError("必须提供已存在的命名测试分支和正整数 BuildID，禁止默认分支")
    builds = _read(root, cfg, "builds")
    if not any(row["build_id"] == build_id for row in builds):
        raise ValueError("当前应用的构建历史中未核实目标 BuildID，请检查权限和最近 100 条构建")
    current = _current(_read(root, cfg, "branches"), branch)
    if current is None:
        raise ValueError("未找到精确匹配的已有测试分支或无法确认当前 BuildID")
    return current


class _Plan(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: Literal[1] = 1
    mode: Literal["sample", "live"]
    app_id: int = Field(gt=0, le=_MAX_ID)
    branch: str
    from_build_id: int = Field(gt=0, le=_MAX_ID)
    to_build_id: int = Field(gt=0, le=_MAX_ID)
    revision: str = Field(pattern="^[a-f0-9]{64}$")
    created_at: str
    expires_at: str
    rollback_of: str | None = None
    nonce: str = Field(pattern="^[a-f0-9]{24}$")
    prior_attempt: str | None = None

    def digest(self):
        return hashlib.sha256(pretty(self.model_dump()).encode()).hexdigest()

    def plan_id(self):
        dt = datetime.fromisoformat(self.created_at)
        prefix = self.mode[0] + "-" + dt.strftime("%Y%m%d%H%M%S%f")
        return prefix + "-" + self.digest()[:20]

    def confirmation(self):
        return f"{self.mode.upper()}:{self.app_id}:{self.branch}:{self.to_build_id}:{self.digest()[-6:].upper()}"


class _Receipt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    plan_id: str
    attempted_at: str
    checked_at: str | None = None
    submission: Literal["accepted", "pending_confirmation", "unknown"] = "unknown"
    status: Literal["verified", "pending_confirmation", "mismatch", "unknown"] = "unknown"
    observed_build_id: int | None = Field(default=None, gt=0, le=_MAX_ID)


def _plan_path(mode, app, plan_id):
    if not isinstance(plan_id, str) or not _PLAN_ID.fullmatch(plan_id) or plan_id[0] != mode[0]:
        raise ValueError("计划编号或沙盒模式不符")
    return f"{_base(mode, app)}/plans/{plan_id}.json"


def _receipt_path(plan):
    return f"{_base(plan.mode, plan.app_id)}/attempts/{plan.plan_id()}.json"


def _latest_path(mode, app, branch):
    return f"{_base(mode, app)}/latest/branch-{branch.casefold()}.txt"


def _last_attempt(root, mode, app, branch):
    path = safe(root, ".steampilot/" + _latest_path(mode, app, branch))
    if not path.exists():
        return None
    previous = limited_text(path, 100)
    if not _PLAN_ID.fullmatch(previous) or previous[0] != mode[0]:
        raise ValueError("分支执行记录异常，请先核实并恢复本地记录")
    return previous


def _load(root, cfg, plan_id):
    mode, app = _scope(cfg)
    path = safe(root, ".steampilot/" + _plan_path(mode, app, plan_id))
    try:
        plan = _Plan.model_validate_json(limited_text(path, 8192))
        created = datetime.fromisoformat(plan.created_at)
        if (
            plan.mode != mode
            or plan.app_id != app
            or not _beta(plan.branch)
            or plan.from_build_id == plan.to_build_id
            or plan.plan_id() != plan_id
            or plan.created_at != _stamp(created.astimezone(UTC))
            or plan.expires_at != _stamp(created + _TTL)
            or plan.rollback_of is not None
            and not _PLAN_ID.fullmatch(plan.rollback_of)
        ):
            raise ValueError
    except (OSError, ValueError, OverflowError, ValidationError):
        raise ValueError("计划不存在、已被修改或不属于当前项目") from None
    path = safe(root, ".steampilot/" + _receipt_path(plan))
    receipt = None
    if path.exists():
        try:
            receipt = _Receipt.model_validate_json(limited_text(path, 8192))
            if receipt.plan_id != plan_id:
                raise ValueError
            for value in (receipt.attempted_at, receipt.checked_at):
                if value is not None and value != _stamp(
                    datetime.fromisoformat(value).astimezone(UTC)
                ):
                    raise ValueError
        except (OSError, ValueError, OverflowError, ValidationError):
            raise ValueError("执行记录无法核实，请人工复核，禁止再次提交") from None
    return plan, receipt


def _expired(plan):
    return not (
        datetime.fromisoformat(plan.created_at) <= _now() < datetime.fromisoformat(plan.expires_at)
    )


def _present(plan, receipt=None):
    status = receipt.status if receipt else ("expired" if _expired(plan) else "planned")
    prefix = "沙盒演练" if plan.mode == "sample" else "真实 Steam 测试分支"
    label = "回退" if plan.rollback_of else "切换"
    summary = f"{prefix} · AppID {plan.app_id} · {plan.branch} · {label} {plan.from_build_id} → {plan.to_build_id}"
    return {
        "ok": True,
        "mode": plan.mode,
        "app_id": plan.app_id,
        "status": status,
        "plan_id": plan.plan_id(),
        "branch": plan.branch,
        "from_build_id": plan.from_build_id,
        "to_build_id": plan.to_build_id,
        "revision": plan.revision,
        "created_at": plan.created_at,
        "expires_at": plan.expires_at,
        "rollback_of": plan.rollback_of,
        "summary": summary,
        "confirmation": plan.confirmation() if status == "planned" else None,
        "attempted_at": receipt.attempted_at if receipt else None,
        "checked_at": receipt.checked_at if receipt else None,
        "submission": receipt.submission if receipt else None,
        "observed_build_id": receipt.observed_build_id if receipt else None,
    }


def _fresh(root, cfg):
    # Project writers use the same lock. A manual file edit can still change
    # the app while checking the branch, so check again just before reserving.
    disk = project.read(root)
    if _scope(disk) != _scope(cfg) or project.revision(disk) != project.revision(cfg):
        raise ValueError("配置已变化，请重新读取项目并制定计划")


def _new(root, cfg, branch, build_id, rollback=None):
    mode, app = _scope(cfg)
    current = _preflight(root, cfg, branch, build_id)
    if rollback is not None and current != rollback.to_build_id:
        raise ValueError("原计划的目标已不在该分支，拒绝覆盖后续变更")
    if current == build_id:
        raise ValueError("此版本已经在目标分支，无需切换")
    _fresh(root, cfg)
    now = _now()
    plan = _Plan(
        mode=mode,
        app_id=app,
        branch=branch,
        from_build_id=current,
        to_build_id=build_id,
        revision=project.revision(cfg),
        created_at=_stamp(now),
        expires_at=_stamp(now + _TTL),
        rollback_of=rollback.plan_id() if rollback else None,
        nonce=secrets.token_hex(12),
        prior_attempt=_last_attempt(root, mode, app, branch),
    )
    path = output(root, _plan_path(mode, app, plan.plan_id()))
    if path.exists():
        raise ValueError("计划编号冲突")
    atomic(path, pretty(plan.model_dump()))
    return _present(plan)


def _reserve(path, plan):
    # Create a durable, exclusive receipt BEFORE a potentially irreversible
    # request. A crash or uncertain result consumes this plan just as success does.
    receipt = _Receipt(plan_id=plan.plan_id(), attempted_at=_stamp(_now()))
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(pretty(receipt.model_dump()))
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise ValueError("计划已执行或执行结果未知，禁止重复提交") from None
    return receipt


def _send(root, cfg, plan):
    if _scope(cfg) != (plan.mode, plan.app_id):
        raise ValueError("应用授权已改变")
    if plan.mode == "sample":
        if plan.to_build_id not in _SAMPLE_BUILDS or plan.branch != "qa":
            raise ValueError("沙盒目标无效")
        atomic(output(root, _base("sample", plan.app_id) + "/qa.txt"), str(plan.to_build_id))
        return "accepted"
    # Legacy adapter's explicit guard is passed only after the stronger
    # one-shot plan, approval, config, expiry and live-state checks.
    result = partner.run(
        root,
        {"app_id": plan.app_id, "sample": False},
        "promote",
        branch=plan.branch,
        build_id=plan.to_build_id,
        confirm=f"PROMOTE {plan.app_id} {plan.to_build_id} {plan.branch}",
    )
    if (
        result.get("app_id") == plan.app_id
        and result.get("build_id") == plan.to_build_id
        and result.get("branch") == plan.branch
        and result.get("dry_run") is False
        and result.get("status") in {"accepted", "pending_confirmation"}
    ):
        return result["status"]
    return "unknown"


def _observe(root, cfg, plan, receipt):
    try:
        current = _current(_read(root, cfg, "branches"), plan.branch)
    except _PROVIDER_ERRORS:
        # A read failure is never a reason to retry a write.
        current = None
    receipt.observed_build_id = current
    receipt.checked_at = _stamp(_now())
    if current == plan.to_build_id:
        receipt.status = "verified"
    elif receipt.submission == "pending_confirmation" and current in (plan.from_build_id, None):
        receipt.status = "pending_confirmation"
    elif current is None or receipt.submission == "unknown":
        receipt.status = "unknown"
    else:
        receipt.status = "mismatch"
    atomic(output(root, _receipt_path(plan)), pretty(receipt.model_dump()))
    result = _present(plan, receipt)
    result["ok"] = receipt.status == "verified"
    result["message"] = {
        "verified": "回读的分支版本与目标一致。仍需实际安装验证。",
        "pending_confirmation": "请求待 Steam 确认，完成后请用 verify 复核。",
        "mismatch": "回读版本与目标不符，请在后台检查后用 verify 复核。",
        "unknown": "无法确认结果。请在后台核实，再用 verify 回读，勿重复提交。",
    }[receipt.status]
    return result


def _apply(root, cfg, plan, receipt, confirm):
    if receipt:
        raise ValueError("计划已经提交，禁止重复执行，请使用 verify 回读")
    if _expired(plan):
        raise ValueError("计划已过期或系统时间异常，请重新制定")
    if plan.revision != project.revision(cfg):
        raise ValueError("项目配置已改变，请重新核对并制定计划")
    if confirm != plan.confirmation():
        raise ValueError("确认短语不匹配，未请求变更")
    if plan.prior_attempt != _last_attempt(root, plan.mode, plan.app_id, plan.branch):
        raise ValueError("制定计划后该分支已有其他提交，请先核实操作结果并重新制定计划")
    current = _preflight(root, cfg, plan.branch, plan.to_build_id)
    if current != plan.from_build_id:
        raise ValueError("测试分支的当前 BuildID 已变化，拒绝覆盖")
    _fresh(root, cfg)
    if _expired(plan):
        raise ValueError("计划已过期，请重新制定")
    receipt = _reserve(output(root, _receipt_path(plan)), plan)
    # Invalidate sibling proposals even if an uncertain write has not appeared
    # on the branch yet. A new intent requires a fresh read and confirmation.
    atomic(output(root, _latest_path(plan.mode, plan.app_id, plan.branch)), plan.plan_id())
    try:
        receipt.submission = _send(root, cfg, plan)
    except _PROVIDER_ERRORS:
        # Steam may have received the request. Read back exactly once even
        # after a transport failure. Never persist raw response/error text.
        receipt.submission = "unknown"
    return _observe(root, cfg, plan, receipt)


def _history(root, cfg):
    mode, app = _scope(cfg)
    directory = _file(root, mode, app, "plans")
    entries = sorted(directory.glob("*.json"), reverse=True)
    plans = []
    skipped = 0
    for path in entries[:50]:
        try:
            plans.append(_present(*_load(root, cfg, path.stem)))
        except (ValueError, OSError):
            skipped += 1
    return {
        "ok": True,
        "mode": mode,
        "app_id": app,
        "status": "ready",
        "plans": plans,
        "skipped": skipped,
        "truncated": len(entries) > 50,
    }


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    """Invoke from authorized transports only. A confirmation is not authorization."""
    required = {
        "status": set(),
        "history": set(),
        "detail": {"plan_id"},
        "plan": {"branch", "build_id"},
        "rollback": {"plan_id"},
        "apply": {"plan_id", "confirm"},
        "verify": {"plan_id"},
    }
    if action not in required or opts.keys() != required[action]:
        raise ValueError("不支持的分支操作或参数不完整")
    root = Path(root).resolve(strict=True)
    cfg = project.validate(cfg)
    _fresh(root, cfg)
    if action == "status":
        return _status(root, cfg)
    if action == "history":
        return _history(root, cfg)
    if action == "detail":
        return _present(*_load(root, cfg, opts["plan_id"]))
    with project.lock(root):
        _fresh(root, cfg)
        if action == "plan":
            return _new(root, cfg, opts["branch"], opts["build_id"])
        plan, receipt = _load(root, cfg, opts["plan_id"])
        if action == "apply":
            return _apply(root, cfg, plan, receipt, opts["confirm"])
        if receipt is None:
            raise ValueError("计划尚未提交，不能核验或回退")
        if action == "verify":
            return _observe(root, cfg, plan, receipt)
        if receipt.status != "verified" or receipt.observed_build_id != plan.to_build_id:
            raise ValueError("只有已回读核验的计划才能生成回退计划")
        return _new(root, cfg, plan.branch, plan.from_build_id, rollback=plan)
