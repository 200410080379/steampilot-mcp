"""Exercise both control transports. No account or real Steam host is used."""

import asyncio
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from steampilot import mcp_server, project, publisher
from steampilot.service import Workspace


@pytest.fixture
def sample(tmp_path):
    return shutil.copytree(
        Path(__file__).resolve().parents[1] / "examples" / "demo",
        tmp_path / "game",
        ignore=shutil.ignore_patterns(".steampilot"),
    )


def test_stdio_roundtrip_elicitation_sandbox(sample):
    approvals = ["decline", "incorrect", "accept", "accept"]
    messages = []

    async def callback(_, params):
        response = approvals.pop(0)
        phrase = params.message.splitlines()[-1]
        assert phrase.startswith("SAMPLE:999901:qa:")
        messages.append(params.message)
        if response == "decline":
            return types.ElicitResult(action="decline")
        return types.ElicitResult(
            action="accept", content={"phrase": phrase if response == "accept" else "no"}
        )

    async def check():
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "HOME", "TEMP", "TMP", "SYSTEMROOT", "USERPROFILE")
        }
        env.update(PYTHONUTF8="1", PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "steampilot", "--project", str(sample), "serve"],
            env=env,
        )
        async with (
            asyncio.timeout(45),
            stdio_client(params) as pipes,
            ClientSession(*pipes, elicitation_callback=callback) as client,
        ):
            await client.initialize()
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert (
                not {
                    "pilot_branches_apply",
                    "pilot_partner_promote",
                    "pilot_publisher_create_board",
                    "pilot_publisher_wishlist",
                    "pilot_create_leaderboard",
                }
                & tools.keys()
            )
            assert set(tools["pilot_execute_branch"].inputSchema["properties"]) == {"plan_id"}

            async def call(name, **kw):
                result = await client.call_tool("pilot_" + name, kw)
                assert not result.isError, result.content
                return result.structuredContent

            step = await call("branches_plan", branch="qa", build_id=1002)
            for _ in range(2):
                assert (await call("execute_branch", plan_id=step["plan_id"]))[
                    "status"
                ] == "cancelled"
                assert (await call("branches_detail", plan_id=step["plan_id"]))[
                    "status"
                ] == "planned"
            after = await call("execute_branch", plan_id=step["plan_id"])
            assert after["status"] == "verified" and after["observed_build_id"] == 1002
            rollback = await call("branches_rollback", plan_id=step["plan_id"])
            assert (await call("execute_branch", plan_id=rollback["plan_id"]))[
                "observed_build_id"
            ] == 1001
            assert len(messages) == 4
            assert (await call("studio_status"))["sample"]
            assert (
                len(
                    (
                        await call(
                            "localization_diff", file="localization/steam.json", item_id="888001"
                        )
                    )["changes"]
                )
                == 4
            )

    asyncio.run(check())


@pytest.mark.parametrize("answer", ["wrong", "cancel", "decline", "accept", "unsupported"])
def test_server_only_leaderboard(tmp_path, monkeypatch, answer):
    project.initialize(tmp_path, "Test", 123)
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    ws = Workspace(tmp_path, partner_read=True, control=True)
    sent = []

    def post(app, cfg, opts):
        assert (
            app == 123
            and opts["name"] == "Race"
            and opts["confirm"].startswith("CREATE_BOARD 123 Race ")
        )
        sent.append(app)
        return {"status": "verified"}

    monkeypatch.setattr(publisher, "_create", post)
    handlers = {}

    def register(**_):
        def save(f):
            handlers[f.__name__] = f
            return f

        return save

    mcp_server._register_interactive(SimpleNamespace(tool=register), ws)

    async def elicit(message, schema):
        if answer == "unsupported":
            raise NotImplementedError
        return SimpleNamespace(
            action="accept" if answer == "wrong" else answer,
            data=schema(phrase=message.splitlines()[-1] if answer == "accept" else ""),
        )

    r = asyncio.run(
        handlers["pilot_create_leaderboard"](SimpleNamespace(elicit=elicit), name="Race")
    )
    assert r["status"] == ("verified" if answer == "accept" else "cancelled")
    assert sent == ([123] if answer == "accept" else [])
    with pytest.raises(ValueError):
        ws.run("publisher.create_board", name="Race", confirm="no")


def test_server_control_not_in_default_mode(tmp_path, monkeypatch):
    project.initialize(tmp_path, "Test", 123)
    workspace = Workspace(tmp_path)
    assert "branches.status" not in workspace.enabled()
    with pytest.raises(ValueError):
        workspace.approve("branches.apply", plan_id="", confirm="")
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    with pytest.raises(ValueError):
        Workspace(tmp_path, readonly=True, control=True, partner_read=True)
    read = Workspace(tmp_path, partner_read=True)
    with pytest.raises(ValueError):
        read.approve("publisher.create_board", name="Race")
    admin = Workspace(tmp_path, control=True, partner_read=True)
    tools = asyncio.run(mcp_server.make_server(admin).list_tools())
    names = {x.name for x in tools}
    assert "pilot_create_leaderboard" in names and "pilot_execute_branch" in names
    assert (
        not {
            "pilot_branches_apply",
            "pilot_publisher_create_board",
            "pilot_run_builder",
            "pilot_publisher_wishlist",
        }
        & names
    )
    for tool in tools:
        assert "confirm" not in tool.inputSchema["properties"]
    with pytest.raises(ValueError, match="停用直接切换"):
        Workspace(tmp_path, cli=True).run(
            "partner.promote", build_id=50, branch="qa", confirm="PROMOTE 123 50 qa"
        )
