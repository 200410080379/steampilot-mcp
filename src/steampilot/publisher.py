"""Bound Steamworks operations. No account data, arbitrary URLs or score mutations."""

from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from datetime import date
from pathlib import Path

import httpx

from .partner import _positive

_HOST = "https://partner.steam-api.com/"
_ENDPOINTS = {
    "schema": _HOST + "ISteamUserStats/GetSchemaForGame/v2/",
    "stats": _HOST + "ISteamUserStats/GetGlobalStatsForGame/v1/",
    "boards": _HOST + "ISteamLeaderboards/GetLeaderboardsForGame/v2/",
    "entries": _HOST + "ISteamLeaderboards/GetLeaderboardEntries/v1/",
    "create_board": _HOST + "ISteamLeaderboards/FindOrCreateLeaderboard/v2/",
    "wishlist": _HOST + "IPartnerFinancialsService/GetAppWishlistReporting/v001/",
    "players": "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/",
}
_SORTS = ("Ascending", "Descending")
_DISPLAYS = ("Numeric", "TimeSeconds", "TimeMilliSeconds")
_OPTIONS = {
    "players": set(),
    "schema": {"language"},
    "achievements": {"language"},
    "stats": {"names"},
    "boards": {"name"},
    "entries": {"board_id", "count"},
    "board_plan": {"name", "sort", "display", "trusted", "friends"},
    "wishlist": {"date"},
}
_OPTIONS["create_board"] = _OPTIONS["board_plan"] | {"confirm"}


def _credential(app, action):
    if action == "players":
        return ""
    if os.environ.get("STEAMPILOT_SERVER") != "1" or os.environ.get("STEAMPILOT_APP_ID") != str(
        app
    ):
        raise ValueError(
            "请在安全服务端启用 STEAMPILOT_SERVER=1 并将 STEAMPILOT_APP_ID 绑定到当前 AppID"
        )
    financial = action == "wishlist"
    source = "STEAM_FINANCIAL_KEY" if financial else "STEAM_PUBLISHER_KEY"
    value = os.environ.get(source, "")
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,256}", value):
        raise ValueError(f"服务端缺少有效的 {source}")
    if value == os.environ.get("STEAM_PUBLISHER_KEY" if financial else "STEAM_FINANCIAL_KEY"):
        raise ValueError("请分开配置财务与发行商密钥")
    return value


def _api(app, action, **inputs):
    """Valve service calls use input_json. Ordinary interfaces take query or form fields."""
    key = _credential(app, action)
    fields = {**inputs, "appid": app}
    write = action == "create_board"
    headers = {"Accept": "application/json", "User-Agent": "SteamPilot"}
    if key:
        headers["x-webapi-key"] = key
    if action == "wishlist":
        fields = {"input_json": json.dumps(fields, separators=(",", ":"))}
    args = {"data": fields} if write else {"params": fields}
    error = (
        "排行榜写入结果未知，请在 Steamworks 核实后再操作" if write else "未取得有效的 Steam 数据"
    )
    try:
        with (
            httpx.Client(trust_env=not key, follow_redirects=False, timeout=15) as client,
            client.stream(
                "POST" if write else "GET", _ENDPOINTS[action], headers=headers, **args
            ) as response,
        ):
            if response.status_code != 200:
                raise ValueError(f"{error}（HTTP {response.status_code}）")
            buf = bytearray()
            for blob in response.iter_bytes(chunk_size=65536):
                if len(buf) + len(blob) > 8_000_000:
                    raise ValueError(f"{error}，响应过大")
                buf.extend(blob)
        try:
            body = json.loads(buf)
            rendered = json.dumps(body, allow_nan=False, ensure_ascii=False)
        except ValueError:
            raise ValueError(error) from None
    except (httpx.HTTPError, OSError, UnicodeError, RecursionError):
        raise ValueError(error) from None
    if not isinstance(body, dict) or not body or (key and key.casefold() in rendered.casefold()):
        raise ValueError(error)
    # ISteamLeaderboards can wrap payloads in result; most other methods use response.
    data = body.get("response", body)
    if isinstance(body.get("result"), dict):
        data = body["result"]
    if (
        not isinstance(data, dict)
        or data.get("result", 1) not in (1, "1")
        or data.get("success") is False
    ):
        raise ValueError(error)
    if "appid" in data and str(data["appid"]) != str(app):
        raise ValueError(f"{error}，返回的 AppID 不符")
    return data


def _rows(value):
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError("Steam 返回的数据表结构异常")
    return value


def _label(value):
    return value if isinstance(value, str) else None


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,20}", value):
        return int(value)
    return None


def _numeric(value):
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,18})?", value):
        return value
    return _integer(value)


def _flag(value):
    return {"0": False, "false": False, "1": True, "true": True}.get(str(value).lower())


def _schema(app, language):
    if (
        not isinstance(language, str)
        or not re.fullmatch(r"[a-z][a-z-]{1,29}", language)
        or language == "all"
    ):
        raise ValueError("请指定单个 Steam 语言代码")
    game = _api(app, "schema", l=language).get("game")
    if (
        not game
        or not isinstance(game, dict)
        or not isinstance(game.get("availableGameStats"), dict)
    ):
        raise ValueError("无法确认 Steam 架构，未将缺失数据当成空列表")
    schema = game["availableGameStats"]
    out = {
        "language": language,
        "game_name": _label(game.get("gameName")),
        "game_version": _integer(game.get("gameVersion")),
    }
    for table in ("achievements", "stats"):
        rows = []
        seen = set()
        for item in _rows(schema.get(table, [])):
            identifier = _label(item.get("name"))
            if not identifier or identifier in seen:
                raise ValueError("Steam 返回空或重复的 API 名称")
            seen.add(identifier)
            row = {"id": identifier, "name": _label(item.get("displayName"))}
            if table == "achievements":
                row.update(
                    description=_label(item.get("description")), hidden=_flag(item.get("hidden"))
                )
            else:
                row["default"] = _numeric(item.get("defaultvalue"))
            rows.append(row)
        out[table] = rows
    return out


def _diff(cfg, schema):
    lang = schema["language"]
    local = {
        a["id"]: a.get("texts", {}).get(lang, {})
        for a in cfg.get("store", {}).get("achievements", [])
    }
    steam = {a["id"]: a for a in schema["achievements"]}
    keys = ("name", "description")
    counts = Counter(
        dict.fromkeys(
            ("matching", "different", "unfilled", "unknown", "local_only", "steam_only"), 0
        )
    )
    rows = []
    for identifier in sorted(local.keys() | steam.keys()):
        left = {k: local[identifier].get(k, "") for k in keys} if identifier in local else None
        right = {k: steam[identifier][k] for k in keys} if identifier in steam else None
        fields = []
        if left is None:
            status = "steam_only"
        elif right is None:
            status = "local_only"
        else:
            issues = {}
            for key in keys:
                a, b = left[key].strip(), right[key]
                if not a and (key == "name" or b):
                    issues[key] = "unfilled"
                elif b is None:
                    issues[key] = "unknown"
                elif a != b.strip():
                    issues[key] = "different"
            fields = list(issues)
            status = next(
                (k for k in ("different", "unfilled", "unknown") if k in issues.values()),
                "matching",
            )
        counts[status] += 1
        rows.append(
            {"id": identifier, "status": status, "local": left, "steam": right, "fields": fields}
        )
    return {
        "language": lang,
        "counts": dict(counts),
        "rows": rows,
        "scope": "API 名称区分大小写。仅比较请求语言，Steam 可能回退，未返回的描述与未发布草稿需后台复核。不会改动成就或玩家进度。",
    }


def _enum(value, labels):
    for number, label in enumerate(labels, 1):
        if str(value).lower() in {str(number), label.lower()}:
            return label
    return None


def _board(raw):
    if not raw or not isinstance(raw, dict):
        raise ValueError("排行榜记录异常")
    data = {k.lower().replace("_", ""): v for k, v in raw.items()}
    name = _label(data.get("name") or data.get("leaderboardname"))
    if not name:
        raise ValueError("排行榜缺少名称")
    return {
        "board_id": _positive(data.get("leaderboardid") or data.get("id"), "LeaderboardID"),
        "name": name,
        "sort": _enum(data.get("leaderboardsortmethod", data.get("sortmethod")), _SORTS),
        "display": _enum(data.get("leaderboarddisplaytype", data.get("displaytype")), _DISPLAYS),
        "entries": _integer(
            data.get("leaderboardentries", data.get("entries", data.get("entrycount")))
        ),
        "trusted": _flag(data.get("onlytrustedwrites")),
        "friends": _flag(data.get("onlyfriendsreads")),
    }


def _list_boards(app):
    data = _api(app, "boards")
    rows = _rows(data.get("leaderboards"))
    if "leaderboardcount" in data and _integer(data["leaderboardcount"]) != len(rows):
        raise ValueError("排行榜数量不一致，无法确定完整列表")
    return [_board(x) for x in rows]


def _entries(app, board_id, count):
    board_id = _positive(board_id, "board_id", 2**31 - 1)
    n = _positive(count, "count", 100)
    data = _api(
        app,
        "entries",
        leaderboardid=board_id,
        rangestart=1,
        rangeend=n,
        datarequest="RequestGlobal",
    )
    if "leaderboardid" in data and _integer(data["leaderboardid"]) != board_id:
        raise ValueError("返回的排行榜编号不符")
    items = _rows(data.get("entries", data.get("leaderboardentries")))
    rows = []
    for item in items[:n]:
        rank = _integer(item.get("rank", item.get("globalrank")))
        score = _integer(item.get("score"))
        if rank is None or score is None:
            raise ValueError("名次或分数格式异常")
        rows.append({"rank": rank, "score": score})
    return {"board_id": board_id, "entries": rows}


def _plan(app, opts):
    name = opts.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,126}", name):
        raise ValueError(
            "请填写 1 到 127 位排行榜 API 名称，限字母、数字、下划线及内部点号或短横线"
        )
    order, display = opts.get("sort", "Descending"), opts.get("display", "Numeric")
    trusted, friends = opts.get("trusted", False), opts.get("friends", False)
    if order not in _SORTS or display not in _DISPLAYS:
        raise ValueError("排序方式或显示方式无效")
    if type(trusted) is not bool or type(friends) is not bool:
        raise ValueError("trusted 和 friends 必须为布尔值")
    board = {
        "name": name,
        "sort": order,
        "display": display,
        "trusted": trusted,
        "friends": friends,
    }
    token = (
        f"CREATE_BOARD {app} {name} {order} {display} trusted={int(trusted)} friends={int(friends)}"
    )
    return {
        "dry_run": True,
        "board": board,
        "confirmation": token,
        "message": "只预览，不联网。相同名称已经存在时保留原设置。创建后请核实客户端写入和好友读取限制。",
    }


def _verified(plan, board, *, existing):
    intent = plan["board"]
    missing = [k for k in intent if board[k] is None]
    conflicts = [k for k in intent if board[k] is not None and board[k] != intent[k]]
    status = "existing" if existing else "verified"
    if conflicts:
        status = "conflict"
    elif missing and not existing:
        status = "unverified"
    return {
        "dry_run": False,
        "ok": not (missing or conflicts),
        "status": status,
        "board": board,
        "requested": intent,
        "unverified_fields": missing,
        "different_fields": conflicts,
        "post_sent": not existing,
    }


def _create(app, cfg, opts):
    plan = _plan(app, opts)
    if opts.get("confirm") in (None, ""):
        return plan
    if opts["confirm"] != plan["confirmation"]:
        raise ValueError("请重新预览，确认短语与应用、名称或设置不一致")
    if app == 480 or cfg.get("sample"):
        raise ValueError("样例不能创建排行榜")
    target = plan["board"]
    name = target["name"]
    for board in _list_boards(app):
        if board["name"].casefold() == name.casefold():
            return _verified(plan, board, existing=True)
    created = _api(
        app,
        "create_board",
        name=name,
        sortmethod=target["sort"],
        displaytype=target["display"],
        createifnotfound="1",
        onlytrustedwrites=str(int(target["trusted"])),
        onlyfriendsreads=str(int(target["friends"])),
    )
    try:
        if created.get("result") not in (1, "1"):
            raise ValueError("缺少明确成功回执")
        assigned = _board(created.get("leaderboard"))
        if assigned["name"] != name:
            raise ValueError("返回的排行榜名称不符")
        confirmed = next(
            (
                b
                for b in _list_boards(app)
                if b["board_id"] == assigned["board_id"] and b["name"] == name
            ),
            None,
        )
        if confirmed is None:
            raise ValueError("暂未读回")
    except ValueError:
        return {
            "dry_run": False,
            "ok": False,
            "status": "unverified",
            "board": target,
            "post_sent": True,
            "message": "创建请求已发送，但未能读回核实。请先检查 Steamworks，勿重复提交。",
        }
    return _verified(plan, confirmed, existing=False)


def _stats(app, names):
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= 20
        or not all(
            isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,127}", name) for name in names
        )
        or len(set(names)) != len(names)
    ):
        raise ValueError("请提供 1 到 20 个不重复的统计 API 名称")
    params = {f"name[{i}]": name for i, name in enumerate(names)}
    data = _api(app, "stats", count=len(names), **params).get("globalstats")
    if data is None or not isinstance(data, dict):
        raise ValueError("未返回全局统计，请确认已启用聚合")
    totals = {}
    for name in names:
        value = data.get(name)
        totals[name] = _numeric(value.get("total")) if isinstance(value, dict) else None
    return {
        "totals": totals,
        "missing": [k for k, v in totals.items() if v is None],
        "scope": "仅返回启用全局聚合的统计。未取得的数值留空，不视为零。",
    }


def _summary(data):
    if data is None or not isinstance(data, dict):
        raise ValueError("愿望单汇总不完整")
    names = ("adds", "deletes", "purchases", "gifts", "adds_windows", "adds_mac", "adds_linux")
    result = {}
    for name in names:
        value = data.get("wishlist_" + name)
        if value is not None and (_integer(value) is None or _integer(value) < 0):
            raise ValueError("愿望单指标格式异常")
        result[name] = _integer(value)
    return result


def _wishlist(app, day):
    if not isinstance(day, str) or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("需以 YYYY-MM-DD 指定 GMT 日期")
    date.fromisoformat(day)
    data = _api(app, "wishlist", date=day)
    result = {"date": day, "timezone": "GMT", "app_min_date": _label(data.get("app_min_date"))}
    if "wishlist_summary" not in data and result["app_min_date"]:
        return {
            **result,
            "available": False,
            "summary": None,
            "message": "该日未取得愿望单汇总，不代表零变动。",
        }
    if str(data.get("appid")) != str(app) or str(data.get("date", "")).replace("/", "-") != day:
        raise ValueError("愿望单应用或日期不符")
    result.update(available=True, summary=_summary(data.get("wishlist_summary")))
    for key, label in (("country", "country_code"), ("language", "language_name")):
        result[key + "_summary"] = [
            {key: _label(item.get(label)), **_summary(item.get("summary_actions"))}
            for item in _rows(data.get(key + "_summary", []))
        ]
    return result


def run(root: Path, cfg: dict, action: str, **opts) -> dict:
    """The CLI and authorized web or interactive MCP operators can request board creation.

    The MCP control entry point requires a successful user elicitation before dispatch.
    No operation here edits existing boards or scores. Financial reads are CLI-only.
    """
    if action not in _OPTIONS or opts.keys() - _OPTIONS[action]:
        raise ValueError("不支持的发行商操作或选项")
    app = _positive(cfg.get("app_id"), "AppID")
    if action != "board_plan" and cfg.get("sample"):
        raise ValueError("离线样例仅可预览排行榜")
    if action == "board_plan":
        data = _plan(app, opts)
    elif action == "create_board":
        data = _create(app, cfg, opts)
    elif action == "players":
        n = _integer(_api(app, action).get("player_count"))
        if n is None or n < 0:
            raise ValueError("未能获取当前在线人数")
        data = {"player_count": n, "scope": "仅当前连接 Steam 的玩家，非日活或销量。"}
    elif action in ("schema", "achievements"):
        schema = _schema(
            app, opts.get("language") or cfg.get("store", {}).get("primary", "english")
        )
        data = schema if action == "schema" else _diff(cfg, schema)
    elif action == "boards":
        name = opts.get("name")
        if name is not None and not isinstance(name, str):
            raise ValueError("排行榜名称应为字符串")
        boards = _list_boards(app)
        data = {
            "total": len(boards),
            "boards": [b for b in boards if not name or b["name"] == name],
        }
    elif action == "entries":
        data = _entries(app, opts.get("board_id"), opts.get("count", 10))
    elif action == "stats":
        data = _stats(app, opts.get("names"))
    else:
        data = _wishlist(app, opts.get("date"))
    return {"app_id": app, "action": action, "ok": True, **data}
