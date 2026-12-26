"""Offline stdio smoke test. Run with the Python environment containing steampilot-mcp."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_TITLE = "Parcel Test"
_GODOT = f'config_version=5\n[application]\nconfig/name="{_TITLE}"\n'.encode()
_COPY = {
    "short": ("给 {player} 送信。", "Deliver a letter to {player}."),
    "long": ("沿着航线找到灯塔。", "Follow the route to the lighthouse."),
    "achievement.FIRST.name": ("第一封信", "First letter"),
    "achievement.FIRST.description": ("完成首次投递。", "Make your first delivery."),
}


class VerificationError(Exception):
    """Failed check with a safe, fixed diagnostic for CI."""


def _check(condition, message):
    if not condition:
        raise VerificationError(message)


def _server(root):
    # Use the console script in this Python environment, never a binary from the
    # game folder or an arbitrary PATH. No repository-relative imports needed.
    executable = Path(sys.executable).with_name(
        "steampilot-mcp.exe" if os.name == "nt" else "steampilot-mcp"
    )
    args = ["--project", str(root)]
    if not executable.is_file():
        executable = Path(sys.executable)
        args = ["-P", "-B", "-c", "from steampilot.cli import server_main; server_main()", *args]
    return StdioServerParameters(
        command=str(executable),
        args=args,
        cwd=root,
        env={"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONSAFEPATH": "1"},
    )


async def _exercise(session: ClientSession, root: Path) -> dict:
    hello = await session.initialize()
    _check(hello.serverInfo.name == "SteamPilot", "unexpected server")
    calls = 0

    async def tool(name, **params):
        nonlocal calls
        calls += 1
        result = await session.call_tool(name, params)
        _check(not result.isError and isinstance(result.structuredContent, dict), f"{name} failed")
        return result.structuredContent

    async def commit(plan):
        _check(
            plan["status"] == "preview" and plan["external_effect"] == "none", "not a local preview"
        )
        reviewed = await tool("pilot_plan_details", plan_id=plan["plan_id"])
        _check(
            reviewed["diff"] == plan["diff"] and reviewed["next_offset"] is None,
            "unexpected or incomplete fixture diff",
        )
        saved = await tool("pilot_commit", plan_id=plan["plan_id"])
        _check(
            saved["ok"]
            and saved["status"] == "saved_local"
            and saved["external_effect"] == "none"
            and saved["revision"] == plan["revision"],
            "local commit failed",
        )
        return saved["revision"]

    initial = await tool("pilot_begin")
    _check(
        initial["state"] == "uninitialized" and not list(root.iterdir()),
        "expected an empty project",
    )
    caps = initial["capabilities"]
    _check(
        caps["local_writes"]
        and not any(
            caps[key]
            for key in (
                "public",
                "publisher_reads",
                "publisher_control",
                "builder",
                "store_backend",
            )
        ),
        "remote capabilities must be disabled",
    )
    # Check an exported folder before creating any SteamPilot project file.
    payload = root / "Export"
    payload.mkdir()
    (payload / "Parcel.exe").write_bytes(b"fictional launch file")
    (payload / "Parcel.pck").write_bytes(b"fictional game resources")
    args = {
        "directory": "Export",
        "platform": "windows",
        "launch": "Parcel.exe",
        "required": ["Parcel.pck"],
    }
    inventory = await tool("pilot_check_build", **args, fingerprint=True)
    _check(
        inventory["ok"] and inventory["files"] == 2 and len(inventory["digest"]) == 64,
        "build check failed",
    )
    blocked = await tool("pilot_check_build", **args, forbidden=["*.pck"])
    _check(
        not blocked["ok"] and blocked["rules"]["pipe.demo_forbidden"] == 1,
        "forbidden payload not detected",
    )
    compared = await tool("pilot_check_build", **args, expected_digest=inventory["digest"])
    _check(
        compared["digest_verified"]
        and not (root / "steam-pilot.json").exists()
        and not (root / ".steampilot").exists(),
        "preflight changed the project",
    )
    source = root / "project.godot"
    source.write_bytes(_GODOT)
    discovery = await tool("pilot_discover")
    _check(
        any(e["engine"] == "Godot" and e["title"] == _TITLE for e in discovery["engines"]),
        "Godot marker not found",
    )
    prepared = await tool(
        "pilot_prepare_project",
        details={"primary": "schinese", "add_languages": ["english"]},
        use_suggestions=True,
    )
    _check(
        set(root.iterdir()) == {source, payload}
        and {f.name: f.read_bytes() for f in payload.iterdir()}
        == {
            "Parcel.exe": b"fictional launch file",
            "Parcel.pck": b"fictional game resources",
        },
        "preparation changed the project without a commit",
    )
    revision = await commit(prepared)
    opened = await tool("pilot_begin")
    _check(
        opened["revision"] == revision and opened["title"] == _TITLE and opened["app_id"] == 0,
        "source discovery invented an AppID or lost the title",
    )

    source_plan = await tool(
        "pilot_edit_copy",
        changes={
            "base": revision,
            "edits": [
                {"language": "schinese", "key": key, "text": _COPY[key][0]}
                for key in ("short", "long")
            ],
            "achievements": [
                {
                    "id": "FIRST",
                    "name": _COPY["achievement.FIRST.name"][0],
                    "description": _COPY["achievement.FIRST.description"][0],
                }
            ],
        },
    )
    revision = await commit(source_plan)
    edits = []
    for offset in (0, 2):
        page = await tool("pilot_translation_queue", language="english", offset=offset, limit=2)
        _check(
            page["revision"] == revision
            and page["total"] == 4
            and page["next_offset"] == (2 if offset == 0 else None),
            "unexpected translation page",
        )
        for row in page["tasks"]:
            key = row["key"]
            _check(
                row["status"] == "missing"
                and row["source"] == _COPY[key][0]
                and row["language"] == "english",
                "unexpected translation input",
            )
            edits.append(
                {
                    "key": key,
                    "language": "english",
                    "text": _COPY[key][1],
                    "reviewed": True,
                    "source_sha256": row["source_sha256"],
                    "target_sha256": row["target_sha256"],
                }
            )
    _check(
        len(edits) == 4 and {e["key"] for e in edits} == set(_COPY), "incomplete translation batch"
    )
    revision = await commit(
        await tool("pilot_edit_copy", changes={"base": revision, "edits": edits})
    )
    queue = await tool("pilot_translation_queue", language="english")
    _check(queue["total"] == 0 and queue["counts"]["current"] == 4, "reviewed fields did not clear")
    for key, (_, expected) in _COPY.items():
        read = await tool("pilot_read_field", language="english", key=key)
        _check(read["revision"] == revision and read["text"] == expected, "field readback mismatch")

    brief = await tool("pilot_release_brief")
    _check(
        brief["revision"] == revision
        and brief["grade"] == "blocked"
        and not brief["build"]["inventory_ok"]
        and brief["store"]["assets"] == 0
        and not brief["manual"]["recorded"],
        "incomplete fixture wrongly appears ready",
    )
    _check(
        all(brief[k]["status"] == "not_requested" for k in ("public", "publisher")),
        "unexpected remote lookup",
    )
    findings = await tool("pilot_findings", level="error", limit=100)
    codes = sorted({row["code"] for row in findings["issues"]})
    _check(
        {"project.appid", "store.missing_asset", "store.screenshots", "store.trailer"}
        <= set(codes),
        "expected missing AppID or artwork diagnostics were absent",
    )
    _check(source.read_bytes() == _GODOT, "source changed")
    return {
        "ok": True,
        "version": initial["version"],
        "transport": "stdio",
        "tool_calls": calls,
        "engine": "Godot",
        "local_commits": 3,
        "reviewed_fields": len(edits),
        "source_unchanged": True,
        "release_grade": brief["grade"],
        "blocking_codes": codes,
        "dlc": "not_assessed",
        "steam": "not_requested",
        "game_executed": False,
        "payload_verified": True,
    }


async def _run():
    with tempfile.TemporaryDirectory(prefix="steampilot-verify-") as temp:
        root = Path(temp).resolve() / "Godot fixture"
        root.mkdir()
        async with (
            asyncio.timeout(90),
            stdio_client(_server(root)) as streams,
            ClientSession(*streams) as session,
        ):
            result = await _exercise(session, root)
        _check((root / "project.godot").read_bytes() == _GODOT, "source changed on shutdown")
        return result


def main():
    try:
        summary = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - return one redacted JSON message to CI
        reason = exc
        while isinstance(reason, BaseExceptionGroup):
            reason = reason.exceptions[0]
        summary = {
            "ok": False,
            "transport": "stdio",
            "error": str(reason)
            if isinstance(reason, VerificationError)
            else type(reason).__name__,
        }
    print(json.dumps(summary, separators=(",", ":")))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
