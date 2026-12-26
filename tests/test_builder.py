"""Offline tests for the optional host-controlled builder. Never launch SteamCMD."""

from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from steampilot import builder, mcp_server, pipe, project
from steampilot.builder import Builder
from steampilot.service import Workspace


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / "game"
    content = root / "payload"
    content.mkdir(parents=True)
    exe = tmp_path / "steamcmd.exe"
    exe.write_bytes(b"not a real executable")
    exe.chmod(0o700)
    (content / "Game.bin").write_bytes(b"game")
    (content / "dev.pdb").write_bytes(b"symbols")
    cfg = {
        "title": "test",
        "app_id": 123,
        "build": {
            "branch": "qa",
            "depots": [
                {
                    "id": 321,
                    "platform": "windows",
                    "root": "payload",
                    "launch": "Game.bin",
                    "exclude": ["*.pdb"],
                }
            ],
            "store_depots": [321],
            "dev_depots": [321],
        },
    }
    (root / "steam-pilot.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("STEAMPILOT_STEAMCMD", str(exe))
    monkeypatch.setenv("STEAMPILOT_ACCOUNT", "private_builder")
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    monkeypatch.setenv("STEAM_PUBLISHER_KEY", "not-real-publisher")
    monkeypatch.setenv("STEAM_FINANCIAL_KEY", "not-real-financial")
    monkeypatch.setenv("steam_financial_key", "not-real-financial")
    monkeypatch.setenv("ANOTHER_HOST_SECRET", "not-real-other")
    seen = []

    def simulate(args, **kw):
        assert kw["shell"] is False
        assert args[0] == str(exe.resolve()) and args[args.index("+login") + 1] == "private_builder"
        assert kw["stdin"] == pipe.subprocess.DEVNULL
        assert not {k.upper() for k in kw["env"]} & {
            "STEAM_PUBLISHER_KEY",
            "STEAM_FINANCIAL_KEY",
            "ANOTHER_HOST_SECRET",
            "STEAMPILOT_ACCOUNT",
        }
        assert kw["env"]["PATH"] == os.environ["PATH"]
        script = Path(args[args.index("+run_app_build") + 1])
        assert (script.parent / "content/321/Game.bin").read_bytes() == b"game"
        assert not (script.parent / "content/321/dev.pdb").exists()
        vdf = pipe.parse_vdf(script.read_text())["appbuild"]
        seen.append(vdf)
        kw["stdout"].write(
            b"private login details\nSuccess! AppID 123 build complete (BuildID 777).\n"
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(pipe.subprocess, "run", simulate)
    return root, project.read(root), exe, seen


def apply(tool, root, cfg, preview):
    return tool.apply(root, cfg, preview["ticket"], preview["confirmation"])


@pytest.mark.parametrize("operation", ["preview", "upload"])
def test_approved_host_snapshot_is_one_shot(host, operation, monkeypatch):
    root, cfg, exe, seen = host
    tool = Builder.configured(root)
    assert "private_builder" not in repr(tool)
    # Subsequent changes to environment selection never change the approved host.
    monkeypatch.setenv("STEAMPILOT_ACCOUNT", "other_user")
    monkeypatch.setenv("STEAMPILOT_STEAMCMD", str(root / "bad.exe"))
    proposal = tool.prepare(root, cfg, operation)
    assert not seen and proposal["expires_in"] == 600
    assert proposal["confirmation"].startswith(
        "UPLOAD:123:qa:" if operation == "upload" else "PREVIEW:123:-:"
    )
    assert proposal["file_count"] == 1 and proposal["bytes"] == 4
    assert (root / proposal["path"]).is_file()
    result = apply(tool, root, cfg, proposal)
    assert result["ok"] and len(seen) == 1
    if operation == "upload":
        assert seen[0]["setlive"] == "qa" and "preview" not in seen[0]
    else:
        assert seen[0]["preview"] == "1" and "setlive" not in seen[0]
    for hidden in ("private_builder", "private login", "not-real-", str(exe)):
        assert hidden not in (str(result) + str(proposal))
    with pytest.raises(ValueError):
        apply(tool, root, cfg, proposal)
    assert len(seen) == 1


def test_failed_confirmation_consumes_approval_and_replacement_invalidates_previous(host):
    root, cfg, exe, seen = host
    tool = Builder.choose(root, 123, exe, "private_builder")
    preview = tool.prepare(root, cfg, "preview")
    upload = tool.prepare(root, cfg, "upload")
    with pytest.raises(ValueError):
        apply(tool, root, cfg, preview)
    with pytest.raises(ValueError):
        tool.apply(root, cfg, upload["ticket"], preview["confirmation"])
    with pytest.raises(ValueError):
        apply(tool, root, cfg, upload)
    assert not seen


def test_failed_new_plan_invalidates_previous(host):
    root, cfg, _, seen = host
    tool = Builder.configured(root)
    p = tool.prepare(root, cfg, "upload")
    bad = root / "payload/.env"
    bad.write_text("fixture")
    assert not tool.prepare(root, cfg, "preview")["ok"]
    bad.unlink()
    with pytest.raises(ValueError):
        apply(tool, root, cfg, p)
    assert not seen


def test_expiry_and_wrong_operation(host, monkeypatch):
    root, cfg, _, seen = host
    tool = Builder.configured(root)
    with pytest.raises(ValueError):
        tool.prepare(root, cfg, "promote")
    clock = SimpleNamespace(monotonic=lambda: 25.0)
    monkeypatch.setattr(builder, "time", clock)
    p = tool.prepare(root, cfg, "preview")
    clock.monotonic = lambda: 625.0
    with pytest.raises(ValueError, match="过期"):
        apply(tool, root, cfg, p)
    assert not seen


@pytest.mark.parametrize(
    "target", ["manifest", "cfg", "payload", "executable", "project", "sample"]
)
def test_changed_after_confirmation_is_not_run(host, target):
    root, cfg, exe, seen = host
    tool = Builder.configured(root)
    p = tool.prepare(root, cfg, "upload")
    if target == "manifest":
        (root / p["path"]).write_text("{}")
    elif target == "payload":
        (root / "payload/Game.bin").write_bytes(b"edit")
        assert not apply(tool, root, cfg, p)["ok"]
    elif target == "cfg":
        (root / "steam-pilot.json").write_text(json.dumps({**cfg, "title": "new"}))
    elif target == "executable":
        exe.write_bytes(b"unapproved replacement")
    elif target == "sample":
        cfg = {**cfg, "sample": True}
    elif target == "project":
        root = root.parent / "other"
        root.mkdir()
        (root / "steam-pilot.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError):
        apply(tool, root, cfg, p)
    assert not seen


@pytest.mark.parametrize(
    "field,value",
    [
        ("STEAMPILOT_ACCOUNT", "anonymous"),
        ("STEAMPILOT_ACCOUNT", "+quit"),
        ("STEAMPILOT_ACCOUNT", ""),
        ("STEAMPILOT_APP_ID", "124"),
        ("STEAMPILOT_APP_ID", "+123"),
        ("STEAMPILOT_APP_ID", ""),
        ("STEAMPILOT_STEAMCMD", "steamcmd.exe"),
        ("STEAMPILOT_STEAMCMD", ""),
    ],
)
def test_host_permission_fields(host, field, value, monkeypatch):
    root, _, _, seen = host
    monkeypatch.setenv(field, value)
    with pytest.raises(ValueError):
        Builder.configured(root)
    assert not seen


def test_cannot_authorize_sample_spacewar_or_project_executable(host):
    root, cfg, exe, seen = host
    local = root / "steamcmd.exe"
    local.write_bytes(b"untrusted")
    local.chmod(0o700)
    with pytest.raises(ValueError):
        Builder.choose(root, 123, local, "private_builder")
    for app, sample in ((123, True), (480, False), (0, False)):
        (root / "steam-pilot.json").write_text(json.dumps({**cfg, "app_id": app, "sample": sample}))
        with pytest.raises(ValueError):
            Builder.choose(root, app, exe, "private_builder")
    assert not seen


def test_builder_stays_separate_from_publisher_and_generic_tools(host):
    root, _, _, seen = host
    tool = Builder.configured(root)
    for unsupported in ({"readonly": True}, {"partner_read": True}, {"cli": True}):
        with pytest.raises(ValueError):
            Workspace(root, builder=tool, **unsupported)
    space = Workspace(root, builder=tool)
    for action in ["builder.apply", "pipe.upload", "pipe.preview", "partner.promote"]:
        with pytest.raises(ValueError):
            space.run(action)
    assert not seen


@pytest.mark.parametrize("answer", ["yes", "decline", "wrong", "unsupported"])
def test_mcp_requires_explicit_trusted_form(host, answer):
    root, _, _, seen = host
    registered = {}

    def register(**kwargs):
        def add(fn):
            registered[fn.__name__] = fn
            return fn

        return add

    mcp_server._register_interactive(
        SimpleNamespace(tool=register), Workspace(root, builder=Builder.configured(root))
    )
    prompts = []

    async def elicit(*, message, schema):
        prompts.append(message)
        if answer == "unsupported":
            raise NotImplementedError
        expected = message.splitlines()[-1]
        return SimpleNamespace(
            action="decline" if answer == "decline" else "accept",
            data=schema(phrase=expected if answer != "wrong" else "not approved"),
        )

    result = asyncio.run(registered["pilot_run_builder"](SimpleNamespace(elicit=elicit), "upload"))
    assert len(prompts) == 1 and "UPLOAD:123:qa:" in prompts[0]
    assert "private_builder" not in prompts[0]
    assert len(seen) == (1 if answer == "yes" else 0)
    assert result["status"] == ("uploaded" if answer == "yes" else "cancelled")


def test_parallel_ticket_consumed_once(host, monkeypatch):
    root, cfg, _, seen = host
    tool = Builder.configured(root)
    proposal = tool.prepare(root, cfg, "preview")
    entered, release = Event(), Event()
    execute = pipe.subprocess.run

    def pause(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return execute(*args, **kwargs)

    monkeypatch.setattr(pipe.subprocess, "run", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, tool, root, cfg, proposal)
        try:
            assert entered.wait(5)
            with pytest.raises(ValueError):
                apply(tool, root, cfg, proposal)
        finally:
            release.set()
        assert first.result()["ok"]
    assert len(seen) == 1


def test_direct_cli_execution_also_gets_sanitized_environment(host):
    root, cfg, exe, seen = host
    review = pipe.run(root, cfg, "manifest")
    result = pipe.run(
        root, cfg, "preview", steamcmd=str(exe), account="private_builder", confirm=review["digest"]
    )
    assert result["ok"] and len(seen) == 1
