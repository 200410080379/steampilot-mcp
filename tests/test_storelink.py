"""Synthetic peers only. No installed provider or browser is used in these tests."""

import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from steampilot import storelink
from steampilot.storelink import StoreLink

SHORT = "app[content][short_description]"
LONG = "app[content][about]"
NOTICE = "Synthetic test terms."
SECRET = "must-not-escape"


class Peer:
    def __init__(self):
        self.calls = []
        self.app = 123
        self.item = "8765"
        self.current = {
            "english": {SHORT: "Old", LONG: "Original", "other": "private"},
            "schinese": {SHORT: "旧文", LONG: "原文"},
        }
        self.before = {"english": {SHORT: "Old"}, "schinese": {SHORT: "旧文"}}
        self.after = {"english": {SHORT: "New"}, "schinese": {SHORT: "新文"}}
        self.issue = ""
        self.inspects = 0

    def count(self):
        return sum(name == "apply" and not args["dry_run"] for name, args in self.calls)

    async def call_tool(self, tool, arguments):
        args = arguments
        self.calls.append((tool, deepcopy(args)))
        data = {"outcome": "ok", "summary": SECRET, "display": SECRET, "next": [SECRET]}
        if tool == "steamworks_open":
            if self.issue == "terms" and not args["accept_risks"]:
                data.update(outcome="needs_input", consent_required=True, text=NOTICE)
            elif self.issue == "unsafe_terms":
                data.update(outcome="needs_input", consent_required=True, text=SECRET)
            else:
                data.update(logged_in=True, username=SECRET)
        elif tool == "init_project":
            assert args["scan"] is False and args["path"].startswith("draft-")
            data.update(created=["steamworks.yaml"])
        elif tool == "set_field":
            assert args["source"] == "user"
            data.update(set=list(args["values"]))
        elif tool == "localization_set":
            assert args["source"] == "user" and args["language"] == "schinese"
            data.update(saved=list(args["translations"]), rejected={})
            if self.issue == "reject":
                data.update(outcome="partial", rejected={"store.about": SECRET})
        elif tool == "steamworks_inspect":
            assert args["what"] == "store_text"
            self.inspects += 1
            if self.issue == "drift" and self.inspects == 3:
                self.current["english"][SHORT] = "Changed"
            data.update(
                appid=self.app,
                steamworks={
                    "item_id": self.item,
                    "languages": deepcopy(self.current),
                    "unrelated": SECRET,
                },
            )
        elif tool == "apply":
            assert args["section"] == "store_text" and args["dry_run"] != args["user_confirmed"]
            assert not (args["remove_extra"] or args["upload_icons"] or args["goes_live_now"])
            ops = [
                {
                    "area": "store_text",
                    "action": "upload",
                    "target": "2 texts",
                    "before": deepcopy(self.before),
                    "after": deepcopy(self.after),
                }
            ]
            if args["dry_run"]:
                data.update(
                    outcome="needs_confirmation", changes=ops, dry_run=True, snapshot="snap"
                )
                if self.issue == "extra":
                    ops[0]["after"]["english"]["outside"] = "no"
                if self.issue == "wrong":
                    ops[0]["before"]["english"][SHORT] = "different"
            elif self.issue == "first":
                text = f"Live-test protocol: {SECRET}"
                return SimpleNamespace(isError=True, content=[SimpleNamespace(text=text)])
            elif self.issue == "timeout":
                raise TimeoutError(SECRET)
            else:
                if self.issue != "missing":
                    for language, changes in self.after.items():
                        self.current[language].update(changes)
                if self.issue == "other":
                    self.current["english"][LONG] = "unexpected"
                data.update(
                    done=ops, still_different=[], applied_fields=["store.short_description"]
                )
                if self.issue == "partial":
                    data.update(outcome="partial", error=SECRET)
        else:
            raise AssertionError(tool)
        return SimpleNamespace(isError=False, structuredContent=data, content=[])


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    root = tmp_path / "game"
    root.mkdir()
    cfg = {
        "title": "Ship",
        "app_id": 123,
        "store": {
            "primary": "english",
            "languages": ["english", "schinese"],
            "texts": {
                "english": {"short": "New", "long": "Original"},
                "schinese": {"short": "新文", "long": ""},
            },
        },
    }
    (root / "steam-pilot.json").write_text(json.dumps(cfg))
    exe = tmp_path / "steamworks-mcp"
    exe.write_text("synthetic peer placeholder")
    exe.chmod(0o700)
    monkeypatch.setenv("STEAMPILOT_STORE_MCP", str(exe))
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    monkeypatch.setattr(storelink, "_TERMS_SHA256", hashlib.sha256(NOTICE.encode()).hexdigest())
    return root, exe


def mock_peer(root, peer):
    @asynccontextmanager
    async def connect():
        yield peer

    obj = StoreLink.configured(root)
    obj._transport = connect
    return obj


@pytest.mark.parametrize(
    "bad", ["wrong_id", "sample", "480", "in_project", "relative", "wrong_name"]
)
def test_environment_binding(setup, bad, monkeypatch):
    root, exe = setup
    if bad == "wrong_id":
        monkeypatch.setenv("STEAMPILOT_APP_ID", "124")
    elif bad == "sample":
        (root / "steam-pilot.json").write_text('{"title":"test","app_id":123,"sample":true}')
    elif bad == "480":
        monkeypatch.setenv("STEAMPILOT_APP_ID", "480")
    else:
        new = exe.rename(root / exe.name if bad == "in_project" else exe.with_name("another"))
        monkeypatch.setenv(
            "STEAMPILOT_STORE_MCP", "steamworks-mcp" if bad == "relative" else str(new)
        )
    with pytest.raises(ValueError):
        StoreLink.configured(root)


def test_consent_and_lazy_lifetime(setup):
    root, _ = setup
    peer = Peer()
    peer.issue = "terms"

    async def exercise():
        obj = mock_peer(root, peer)
        async with obj.session():
            assert (await obj.terms())["app_id"] == 123 and not obj._task
            assert (await obj.inspect())["blocked"] and not obj._task
            assert (await obj.open(accept_risks=True))["blocked"] and not peer.calls
            assert (await obj.open())["terms"] == NOTICE
            assert (await obj.open())["status"] == "terms_required"
            assert len(peer.calls) == 1
            assert (await obj.open(accept_risks=True))["logged_in"]
            inspected = await obj.inspect()
            assert inspected["texts"]["english"]["short"] == "Old"
            assert SECRET not in str(inspected) and "private" not in str(inspected)
        assert obj._client is None and obj._task is None

    asyncio.run(exercise())


def test_untrusted_notice_hidden(setup):
    peer = Peer()
    peer.issue = "unsafe_terms"

    async def exercise():
        async with mock_peer(setup[0], peer).session() as link:
            result = await link.open()
            assert result["blocked"] and SECRET not in str(result)
            assert (await link.open(accept_risks=True))["blocked"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("mode", "status", "writes"),
    [
        ("ok", "verified", 1),
        ("demo", "verified", 1),
        ("first", "blocked", 1),
        ("wrong_phrase", "blocked", 0),
        ("local", "blocked", 0),
        ("item", "blocked", 0),
        ("app", "blocked", 0),
        ("extra", "blocked", 0),
        ("wrong", "blocked", 0),
        ("reject", "blocked", 0),
        ("drift", "blocked", 0),
        ("timeout", "unverified", 1),
        ("missing", "unverified", 1),
        ("partial", "unverified", 1),
        ("other", "unverified", 1),
    ],
)
def test_change_control(setup, mode, status, writes):
    root, _ = setup
    peer = Peer()
    cfg = root / "steam-pilot.json"
    if mode == "demo":
        cfg.write_text(
            json.dumps({**json.loads(cfg.read_text()), "kind": "demo", "base_app_id": 122})
        )

    async def exercise():
        async with mock_peer(root, peer).session() as link:
            assert (await link.open())["ok"]
            plan = await link.plan()
            assert plan["dry_run"] and len(plan["changes"]) == 2
            assert all(row["field"] == "short" for row in plan["changes"])
            assert "apply" not in [tool for tool, _ in peer.calls]
            peer.issue = mode
            if mode == "item":
                peer.item = "7654"
            if mode == "app":
                peer.app = 777
            if mode == "local":
                cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "title": "Changed"}))
            token = plan["confirmation"]
            result = await link.apply(plan["plan_id"], "bad" if mode == "wrong_phrase" else token)
            assert SECRET not in str(result) and SECRET not in str(plan)
            assert result["status"] == status
            assert result["ok"] == (status == "verified")
            assert (await link.apply(plan["plan_id"], token))["blocked"]
            assert peer.count() == writes
            assert "restore_snapshot" not in [name for name, _ in peer.calls]
            if mode == "demo":
                assert all(
                    args["app"] == "demo"
                    for name, args in peer.calls
                    if name in ("apply", "steamworks_inspect")
                )
            if mode == "first":
                assert "首次回写验证" in result["message"]
            if writes and mode != "first":
                assert peer.calls[-1][0] == "steamworks_inspect"
        assert sorted(p.name for p in root.iterdir()) == ["steam-pilot.json"]

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="standalone fixture uses a POSIX shebang")
def test_real_sdk_with_synthetic_stdio(setup, monkeypatch):
    """Spin up only our tiny fake JSON-RPC responder, not the real third-party binary."""
    root, exe = setup
    monkeypatch.setenv("STEAM_PUBLISHER_KEY", "not-for-child")
    monkeypatch.setenv("STEAM_FINANCIAL_KEY", "not-for-child")
    exe.write_text(
        """#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
assert not ("STEAM_PUBLISHER_KEY" in os.environ or "STEAM_FINANCIAL_KEY" in os.environ)
assert Path.cwd()==Path(os.environ["STEAMWORKS_MCP_ROOT"])
assert Path(os.environ["STEAMWORKS_MCP_HOME"]).name=="provider"
tools=["server_info","steamworks_open","init_project","steamworks_inspect"]
opened=False
for line in sys.stdin:
    obj=json.loads(line)
    if "id" not in obj:continue
    method=obj["method"]
    if method=="initialize":
        result={"protocolVersion":obj["params"]["protocolVersion"],"serverInfo":{"name":"test","version":"0.1"},"capabilities":{"tools":{}}}
    elif method=="tools/list":
        result={"tools":[{"name":k,"inputSchema":{"type":"object"}} for k in tools]}
    elif method=="tools/call":
        action=obj["params"]["name"]
        assert action in tools
        data={"outcome":"ok"}
        if action=="server_info":
            data.update(version="0.5.3",workspace_root=str(Path.cwd()),browser_mode=True,
                publisher_key_configured=False,web_api_key_configured=False,steamcmd_configured=False)
        elif action=="steamworks_open":
            assert not obj["params"]["arguments"]["accept_risks"]
            data.update(logged_in=True)
            opened=True
        elif action=="init_project":
            assert opened
            data.update(created=["steamworks.yaml"])
        else:
            assert opened
            data.update(appid=123,steamworks={"item_id":"1234","languages":{"english":{"app[content][about]":"hello"}}})
        result={"content":[{"type":"text","text":json.dumps(data)}],"structuredContent":data}
    else:
        result={}
    print(json.dumps({"jsonrpc":"2.0","id":obj["id"],"result":result}),flush=True)
""",
        encoding="utf-8",
    )

    async def exercise():
        async with StoreLink.configured(root).session() as link:
            assert not (root.parent / "home/.steampilot-storelink").exists()
            assert (await link.open())["ok"]
            view = await asyncio.create_task(link.inspect())
            assert view["texts"]["english"]["long"] == "hello"
            assert len((await link.plan())["changes"]) == 3

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["expired", "same", "newer"])
def test_revoke_pending_plan(setup, mode, monkeypatch):
    peer = Peer()

    async def exercise():
        async with mock_peer(setup[0], peer).session() as link:
            await link.open()
            plan = await link.plan()
            if mode == "expired":
                now = storelink.time.monotonic()
                monkeypatch.setattr(storelink, "time", SimpleNamespace(monotonic=lambda: now + 601))
            else:
                if mode == "same":
                    for lang, saved in peer.after.items():
                        peer.current[lang].update(saved)
                result = await link.plan()
                assert result["status"] == ("unchanged" if mode == "same" else "planned")
            assert (await link.apply(plan["plan_id"], plan["confirmation"]))["blocked"]
            assert not peer.count()

    asyncio.run(exercise())


def test_single_language_uses_isolated_source_and_full_readback(setup):
    peer = Peer()
    del peer.before["english"], peer.after["english"]

    async def exercise():
        async with mock_peer(setup[0], peer).session() as link:
            await link.open()
            for value in ([], ["unconfigured"], ["english", "schinese"], "schinese"):
                assert (await link.plan(languages=value))["blocked"]
            plan = await link.plan(languages=["schinese"])
            assert [c["language"] for c in plan["changes"]] == ["schinese"]
            result = await link.apply(plan["plan_id"], plan["confirmation"])
            assert result["status"] == "verified"
            assert peer.current["english"][SHORT] == "Old"
            values = next(args["values"] for tool, args in peer.calls if tool == "set_field")
            assert values == {
                "source_language": "schinese",
                "target_languages": [],
                "store.short_description": "新文",
            }
            assert all(tool != "localization_set" for tool, _ in peer.calls)

    asyncio.run(exercise())
