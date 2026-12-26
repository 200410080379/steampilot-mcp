"""Run a real FastMCP client and server. The last hop is a synthetic in-memory peer."""

import asyncio
import hashlib
import json
import os
import sys
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session as connect

from steampilot import mcp_server, project, storelink
from steampilot.service import Workspace
from steampilot.storelink import StoreLink

SHORT = "app[content][short_description]"
LONG = "app[content][about]"
TERMS = "Synthetic permission notice"
SECRET = "do-not-return-upstream-diagnostics"


class Backend:
    def __init__(self):
        self.calls = []
        self.notices = []
        self.answers = []
        self.needs_terms = False
        self.ignore_write = False
        self.remote = {
            "english": {SHORT: "Cloud mail", LONG: "A routing puzzle."},
            "schinese": {SHORT: "云海"},
        }
        self.changes = []

    @asynccontextmanager
    async def transport(self):
        self.calls.append("start")
        try:
            yield self
        finally:
            self.calls.append("stop")

    async def confirmation(self, _, params):
        self.notices.append(params.message)
        answer = self.answers.pop(0) if self.answers else "accept"
        if answer in ("decline", "cancel"):
            return types.ElicitResult(action=answer)
        phrase = params.message.splitlines()[-1] if answer == "accept" else "WRONG"
        return types.ElicitResult(action="accept", content={"phrase": phrase})

    async def call_tool(self, tool, arguments):
        self.calls.append(tool)
        response = {"outcome": "ok", "display": SECRET, "next": [SECRET]}
        if tool == "steamworks_open":
            if arguments["accept_risks"]:
                self.calls.append("accept_terms")
                self.needs_terms = False
            if self.needs_terms:
                response.update(outcome="needs_input", consent_required=True, text=TERMS)
            else:
                response.update(logged_in=True, username=SECRET)
        elif tool == "init_project":
            assert arguments["appid"] == 123 and arguments["scan"] is False
            response["created"] = ["steamworks.yaml"]
        elif tool == "steamworks_inspect":
            assert arguments["what"] == "store_text" and arguments["app"] == "main"
            response.update(
                appid=123, steamworks={"item_id": "456", "languages": deepcopy(self.remote)}
            )
        elif tool == "set_field":
            values = arguments["values"]
            assert values["source_language"] == "english" and not values["target_languages"]
            self.changes = [
                {
                    "area": "store_text",
                    "action": "upload",
                    "target": "english short",
                    "before": {"english": {SHORT: self.remote["english"][SHORT]}},
                    "after": {"english": {SHORT: values["store.short_description"]}},
                }
            ]
            response["set"] = list(values)
        elif tool == "apply":
            assert arguments["section"] == "store_text"
            assert arguments["dry_run"] != arguments["user_confirmed"]
            assert arguments["remove_extra"] is False and arguments["goes_live_now"] is False
            if arguments["dry_run"]:
                self.calls.append("dry_run")
                response.update(
                    outcome="needs_confirmation", dry_run=True, changes=self.changes, snapshot="s"
                )
            else:
                self.calls.append("write")
                if not self.ignore_write:
                    self.remote["english"].update(self.changes[0]["after"]["english"])
                response.update(
                    done=self.changes,
                    still_different=[],
                    applied_fields=["store.short_description"],
                )
        else:
            raise AssertionError(tool)
        return SimpleNamespace(structuredContent=response, isError=False, content=[])


@pytest.fixture
def game(tmp_path, monkeypatch):
    root = tmp_path / "fiction"
    root.mkdir()
    cfg = {
        "app_id": 123,
        "title": "Sky",
        "store": {
            "primary": "english",
            "languages": ["english", "schinese"],
            "texts": {
                "english": {"short": "Sky Parcel", "long": "A routing puzzle."},
                "schinese": {"short": "云海邮局"},
            },
        },
    }
    (root / "steam-pilot.json").write_text(json.dumps(cfg), encoding="utf-8")
    path = tmp_path / "steamworks-mcp"
    path.write_text("Only a placeholder. Never start this file.", encoding="utf-8")
    path.chmod(0o700)
    monkeypatch.setenv("STEAMPILOT_STORE_MCP", str(path))
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    monkeypatch.setattr(storelink, "_TERMS_SHA256", hashlib.sha256(TERMS.encode()).hexdigest())
    peer = Backend()
    link = StoreLink.configured(root)
    monkeypatch.setattr(link, "_transport", peer.transport)

    @asynccontextmanager
    async def live(*, readonly=False, elicitation=True):
        server = mcp_server.make_server(Workspace(root, readonly=readonly), store_link=link)
        async with (
            asyncio.timeout(20),
            connect(
                server, elicitation_callback=peer.confirmation if elicitation else None
            ) as client,
        ):
            tools = {t.name: t for t in (await client.list_tools()).tools}

            async def call(tool, *, error=False, **params):
                result = await client.call_tool("pilot_" + tool, params)
                assert SECRET not in str(result)
                assert result.isError is error, result.content
                return result.structuredContent

            yield call, tools

    return root, peer, link, live


@pytest.mark.parametrize("answer", ["decline", "cancel", "wrong", "unsupported"])
def test_connection_requires_an_interactive_operator(game, answer):
    _, peer, _, live = game
    peer.answers = [answer]

    async def check():
        async with live(elicitation=answer != "unsupported") as (call, _):
            assert (await call("store_connect"))["status"] == "cancelled"
            assert (await call("store_read"))["blocked"]
            assert not peer.calls

    asyncio.run(check())


def test_upstream_consent_needs_a_second_form(game):
    _, peer, _, live = game
    peer.needs_terms = True
    peer.answers = ["accept", "decline", "accept", "accept"]

    async def check():
        async with live() as (call, _):
            assert (await call("store_connect"))["status"] == "cancelled"
            assert (await call("store_read"))["blocked"]
            assert len(peer.notices) == 2 and TERMS in peer.notices[-1]
            assert "accept_terms" not in peer.calls
            assert (await call("store_connect"))["logged_in"]
            assert peer.calls.count("start") == 1 and peer.calls.count("accept_terms") == 1
            assert peer.notices[0].splitlines()[-1].startswith("CONNECT 123 ")
            assert peer.notices[-1].splitlines()[-1].startswith("ACCEPT 123 ")
        assert peer.calls[-1] == "stop"

    asyncio.run(check())


@pytest.mark.parametrize("readonly", [True, False])
def test_read_and_pull_do_not_commit_implicitly(game, readonly):
    root, peer, _, live = game

    async def check():
        async with live(readonly=readonly) as (call, tools):
            assert not peer.calls
            before = await call("begin")
            assert not peer.calls
            for suffix in ("store_plan", "store_apply", "commit"):
                assert ("pilot_" + suffix in tools) == (not readonly)
            assert (await call("store_connect"))["ok"]
            info = await call("store_read")
            assert "texts" not in info and info["languages"]["english"]["short"] == 10
            part = await call("store_read", language="english", field="short", limit=5)
            assert part["next_offset"] == 5 and part["texts"] == {"short": "Cloud"}
            last = await call(
                "store_read", language="english", field="short", offset=part["next_offset"]
            )
            assert last["texts"] == {"short": " mail"} and last["next_offset"] is None
            await call("store_read", language="bogus", error=True)
            await call("store_read", limit=16001, error=True)
            args = {
                "base": before["revision"],
                "language": "english",
                "remote_revision": info["revision"],
            }
            await call("store_pull", **{**args, "base": "stale"}, error=True)
            await call("store_pull", **{**args, "remote_revision": "stale"}, error=True)
            plan = await call("store_pull", **args)
            assert plan["status"] == "preview" and plan["item_id"] == "456"
            assert project.read(root)["store"]["texts"]["english"]["short"] == "Sky Parcel"
            if not readonly:
                await call("commit", plan_id=plan["plan_id"])
                assert project.read(root)["store"]["texts"]["english"]["short"] == "Cloud mail"
            assert "apply" not in peer.calls

    asyncio.run(check())


@pytest.mark.parametrize(
    ("mode", "expect"),
    [
        ("cancel", "cancelled"),
        ("decline", "cancelled"),
        ("wrong", "cancelled"),
        ("expired", "blocked"),
        ("remote_drift", "blocked"),
        ("local_drift", "blocked"),
        ("verified", "verified"),
        ("no_update", "unverified"),
    ],
)
def test_apply_requires_current_plan_and_readback(game, mode, expect):
    root, peer, link, live = game

    async def check():
        async with live() as (call, tools):
            assert set(tools["pilot_store_apply"].inputSchema["properties"]) == {"plan_id"}
            assert (await call("store_connect"))["ok"]
            stale = await call("store_plan")
            plan = await call("store_plan", language="english")
            assert "confirmation" not in plan and len(plan["changes"]) == 1
            assert plan["changes"][0]["field"] == "short"
            await call("store_apply", plan_id=stale["plan_id"], error=True)
            if mode in ("cancel", "decline", "wrong"):
                peer.answers = [mode]
            elif mode == "expired":
                link._plan = replace(link._plan, expires=0)
            elif mode == "remote_drift":
                peer.remote["schinese"][SHORT] = "不同语言有变化"
            elif mode == "local_drift":
                cfg = project.read(root)
                cfg["title"] = "Changed"
                (root / "steam-pilot.json").write_text(json.dumps(cfg), encoding="utf-8")
            elif mode == "no_update":
                peer.ignore_write = True
            result = await call("store_apply", plan_id=plan["plan_id"])
            assert result["status"] == expect
            assert "Sky Parcel" in peer.notices[-1] and "Cloud mail" in peer.notices[-1]
            assert "AppID 123" in peer.notices[-1] and "ItemID 456" in peer.notices[-1]
            await call("store_apply", plan_id=plan["plan_id"], error=True)
            if mode in ("verified", "no_update"):
                assert peer.calls.count("write") == 1
                assert peer.calls[-5:] == [
                    "dry_run",
                    "steamworks_inspect",
                    "apply",
                    "write",
                    "steamworks_inspect",
                ]
                assert result["published"] is False
            else:
                assert "apply" not in peer.calls

    asyncio.run(check())


@pytest.mark.parametrize("new", ["x" * 16001, "malformed\u202etext"])
def test_never_hide_part_of_the_confirmation(game, new):
    _, peer, _, live = game
    peer.remote["english"][SHORT] = new

    async def check():
        async with live() as (call, _):
            await call("store_connect")
            await call("store_plan", language="english", error=True)
            await call("store_apply", plan_id="not-a-plan", error=True)
            assert "apply" not in peer.calls

    asyncio.run(check())


@pytest.mark.skipif(os.name != "posix", reason="The synthetic server script needs a POSIX shebang")
def test_nested_stdio_uses_only_synthetic_tools(game):
    """Exercise the packaged command entry and a second real FastMCP transport."""
    root, peer, _, _ = game
    home = root.parent / "clean-home"
    home.mkdir()
    # This is a test-only MCP server. It has no browser, Steam client or external API.
    exe = root.parent / "steamworks-mcp"
    exe.write_text(
        """#!/usr/bin/env python3
import sys
sys.dont_write_bytecode=True
import os
from typing import Any
from mcp.server.fastmcp import FastMCP

app=FastMCP("Offline upstream fixture",log_level="ERROR")
current="Cloud mail"
target=None
opened=False
field="app[content][short_description]"

@app.tool()
def server_info() -> dict[str,Any]:
    return dict(outcome="ok",version="0.5.3",workspace_root=os.getcwd(),browser_mode=True,
                publisher_key_configured=False,web_api_key_configured=False,steamcmd_configured=False)

@app.tool()
def steamworks_open(accept_risks:bool) -> dict[str,Any]:
    global opened
    assert not accept_risks
    opened=True
    return dict(outcome="ok",logged_in=True)

@app.tool()
def init_project(path:str,appid:int,scan:bool) -> dict[str,Any]:
    assert opened and not scan and appid==123 and path.startswith("draft-")
    return dict(outcome="ok",created=["steamworks.yaml"])

@app.tool()
def steamworks_inspect(path:str,what:str,app:str) -> dict[str,Any]:
    assert what=="store_text" and app=="main" and opened
    return dict(outcome="ok",appid=123,steamworks={"item_id":"456","languages":{
        "english":{field:current, "app[content][about]":"A routing puzzle."}}})

@app.tool()
def set_field(path:str,values:dict[str,Any],source:str) -> dict[str,Any]:
    global target
    assert source=="user" and values["target_languages"]==[]
    target=values["store.short_description"]
    return dict(outcome="ok",set=list(values))

@app.tool()
def apply(path:str,section:str,app:str,dry_run:bool,user_confirmed:bool,remove_extra:bool,upload_icons:bool,goes_live_now:bool) -> dict[str,Any]:
    global current
    assert section=="store_text" and app=="main" and dry_run!=user_confirmed
    assert not (remove_extra or upload_icons or goes_live_now)
    ops=[dict(area="store_text",action="upload",target="summary",
              before={"english":{field:current}},after={"english":{field:target}})]
    if dry_run:
        return dict(outcome="needs_confirmation",changes=ops,snapshot="dummy",dry_run=True)
    current=target
    return dict(outcome="ok",done=ops,still_different=[],applied_fields=["store.short_description"])

app.run()
""",
        encoding="utf-8",
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-B",
            "-c",
            "from steampilot.cli import server_main; server_main()",
            "--project",
            str(root),
            "--store-backend",
        ],
        env={
            "HOME": str(home),
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "STEAMPILOT_APP_ID": "123",
            "STEAMPILOT_STORE_MCP": str(exe),
        },
    )

    async def check():
        async with (
            asyncio.timeout(35),
            stdio_client(params) as streams,
            ClientSession(*streams, elicitation_callback=peer.confirmation) as client,
        ):
            await client.initialize()

            async def call(name, **args):
                response = await client.call_tool("pilot_store_" + name, args)
                assert not response.isError, response.content
                return response.structuredContent

            assert not (home / ".steampilot-storelink").exists()
            assert (await call("connect"))["ok"]
            assert (await call("read", language="english"))["texts"]["short"] == "Cloud mail"
            plan = await call("plan", language="english")
            assert (await call("apply", plan_id=plan["plan_id"]))["status"] == "verified"
            assert (await call("read", language="english"))["texts"]["short"] == "Sky Parcel"
            assert len(peer.notices) == 2

    asyncio.run(check())
