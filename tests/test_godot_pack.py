"""Synthetic directories for unit tests. scripts/verify_godot.py runs real exports."""

from __future__ import annotations

import asyncio
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from steampilot import pipe, project
from steampilot.agent import Agent, Packaging
from steampilot.common import CONFIG, pretty
from steampilot.mcp_server import make_server
from steampilot.preflight import check_build
from steampilot.service import Workspace

OPTS = {"directory": "Game", "platform": "windows", "launch": "Sky.exe"}
RULE = ["res://Full/Secret.tscn"]


def pack(*names, version=4, flags=2, entry_flags=0):
    rows = struct.pack("<I", len(names))
    for n, name in enumerate(names):
        payload = name.encode("utf-8") if isinstance(name, str) else name
        payload += b"\0" * (-len(payload) % 4)
        rows += (
            struct.pack("<I", len(payload)) + payload + struct.pack("<QQ16xI", n, 1, entry_flags)
        )
    content = b"x" * len(names)
    table = 96 if version == 2 else 112 + len(content)
    base = table + len(rows) if version == 2 else 112
    header = struct.pack("<4s5IQ", b"GDPC", version, 4, 4, 1, flags, base)
    if version == 2:
        return header.ljust(96, b"\0") + rows + content
    return (header + struct.pack("<Q", table)).ljust(112, b"\0") + content + rows


@pytest.fixture()
def game(tmp_path):
    folder = tmp_path / "Game"
    folder.mkdir()
    (folder / "Sky.exe").write_bytes(b"dummy")
    return folder


def scan(game, patterns=RULE, **kw):
    return check_build(game.parent, **OPTS, godot_forbidden=patterns, **kw)


@pytest.mark.parametrize("version", [2, 3, 4])
@pytest.mark.parametrize(
    "path", ["Full/Secret.tscn", "res://Full/Secret.tscn.remap", "full/secret.tscn.import"]
)
def test_hidden_asset_blocks_release_with_exact_rule_or_alias(game, version, path):
    sample = pack("Demo/Intro.tscn.remap", path, version=version)
    file = game / "Game.pck"
    file.write_bytes(sample)
    assert check_build(game.parent, **OPTS, forbidden=["Full/*"])["ok"]
    result = scan(game, fingerprint=True)
    assert result["grade"] == "blocked" and result["digest"] is None
    assert result["godot_pack_check"] == {
        "requested": True,
        "hits": 1,
        "entries": 2,
        "checked": 1,
        "incomplete": False,
    }
    assert result["issues"][0]["code"] == "pipe.pck_forbidden"
    assert result["issues"][0]["path"] == "Game/Game.pck::res://" + path.removeprefix("res://")
    assert file.read_bytes() == sample and not (game.parent / ".steampilot").exists()


def test_no_double_count_when_both_logical_and_stored_names_match(game):
    (game / "Game.pck").write_bytes(pack("Full/Secret.tscn.remap", "Other/Flying.tscn"))
    result = scan(game, ["Full/*.tscn", "*.remap", "res://Full/Secret.tscn.remap"])
    assert result["godot_pack_check"]["hits"] == 1
    assert result["rules"] == {"pipe.pck_forbidden": 1}


def test_utf8_normalization_and_capped_examples(game):
    names = [f"地图/Cafe\u0301-{i}.tscn" for i in range(33)]
    (game / "One.PCK").write_bytes(pack(*names))
    (game / "Two.pck").write_bytes(pack("Demo/Intro.tscn"))
    result = scan(game, ["地图/Café-*.tscn"])
    assert result["godot_pack_check"]["hits"] == 33
    assert result["godot_pack_check"]["checked"] == 2
    assert len(result["issues"]) == 20
    assert all("Café" in i["path"] for i in result["issues"])


@pytest.mark.parametrize(
    "invalid",
    [
        b"not a pack",
        pack("x")[:35],
        pack("x")[:-1],
        pack(),
        pack("x", version=1),
        pack("x", flags=1),
        pack("x", flags=4),
        pack("x", entry_flags=1),
        pack("x", entry_flags=2),
        pack(b"\xff"),
        pack("../outside"),
        pack("res://"),
        pack("a\0b"),
        pack("a" * 4097),
        pack("x")[:32] + struct.pack("<Q", 2**63),
        pack("x")[:113] + struct.pack("<I", 2**31),
    ],
)
def test_unavailable_directory_does_not_pass_implicitly(game, invalid):
    (game / "Game.pck").write_bytes(invalid)
    result = scan(game)
    assert result["rules"] == {"pipe.pck_unchecked": 1}
    assert result["godot_pack_check"]["incomplete"] and not result["ok"]
    assert scan(game, [])["ok"]


def test_missing_pack_and_bad_patterns(game):
    assert scan(game)["rules"] == {"pipe.pck_missing": 1}
    for bad in [["res://../outside"], ["[Oo]ther"], ["*"] * 65, ["A" * 513]]:
        with pytest.raises(ValueError):
            scan(game, bad)


def project_config():
    return project.validate(
        {
            "title": "Test",
            "app_id": 700,
            "kind": "demo",
            "base_app_id": 701,
            "build": {
                "depots": [{"id": 702, "root": "Game", "launch": "Sky.exe", "platform": "windows"}],
                "godot_forbidden": RULE,
                "demo_forbidden": ["Full/*"],
                "store_depots": [702],
                "dev_depots": [702],
            },
        }
    )


def test_configured_checks_apply_to_staged_bytes_and_never_auto_exclude_the_pack(game, tmp_path):
    cfg = project_config()
    (tmp_path / CONFIG).write_text(pretty(cfg), encoding="utf-8")
    (game / "Parcel.pck").write_bytes(pack("Full/Secret.tscn.remap"))
    before = pipe.run(tmp_path, cfg, "manifest")
    assert not before["ok"] and not before.get("upload_confirmation")
    assert "pipe.pck_forbidden" in [i["code"] for i in before["issues"]]
    agent = Agent(Workspace(tmp_path))
    preview = agent.fix_packaging(project.revision(cfg))
    assert preview["excluded"] == [] and preview["files_removed"] == 0
    stage = tmp_path / "stage"
    manifest, issues = pipe._scan(tmp_path, cfg, stage=stage)
    assert manifest["godot_pack_check"]["hits"] == 1
    assert [i["code"] for i in issues] == ["pipe.pck_forbidden"]
    assert (stage / "702" / "Parcel.pck").read_bytes() == (game / "Parcel.pck").read_bytes()
    (game / "Parcel.pck").write_bytes(pack("Demo/Start.tscn"))
    ok = pipe.run(tmp_path, cfg, "manifest")
    assert ok["ok"] and ok["upload_confirmation"]
    assert pipe.audit(tmp_path, cfg) == []


def test_user_can_preview_a_rule_without_committing_it(game, tmp_path):
    cfg = project_config()
    cfg["build"]["godot_forbidden"] = []
    (tmp_path / CONFIG).write_text(pretty(cfg), encoding="utf-8")
    (game / "Parcel.pck").write_bytes(pack("Full/Secret.tscn.remap"))
    agent = Agent(Workspace(tmp_path, readonly=True))
    result = agent.configure(project.revision(cfg), None, Packaging(godot_forbidden=RULE), None)
    assert result["status"] == "preview" and "godot_forbidden" in result["diff"]
    assert project.read(tmp_path)["build"]["godot_forbidden"] == []


def test_mcp_and_action_match_but_only_local_mcp_returns_the_path(game, tmp_path):
    (game / "Private.pck").write_bytes(pack("Full/Secret.tscn.remap"))

    async def verify():
        async with create_connected_server_and_client_session(
            make_server(Workspace(tmp_path, readonly=True))
        ) as client:
            result = await client.call_tool("pilot_check_build", {**OPTS, "godot_forbidden": RULE})
            assert result.structuredContent["godot_pack_check"]["hits"] == 1
            assert result.structuredContent["issues"][0]["path"].endswith("Secret.tscn.remap")

    asyncio.run(verify())
    out = tmp_path / "runner"
    script = Path(__file__).resolve().parents[1] / "scripts" / "preflight_action.py"
    env = {
        **os.environ,
        "GITHUB_WORKSPACE": str(tmp_path),
        "GITHUB_OUTPUT": str(out),
        "PILOT_DIR": "Game",
        "PILOT_LAUNCH": "Sky.exe",
        "PILOT_OS": "windows",
        "PILOT_GODOT_FORBIDDEN": "Full/*",
    }
    result = subprocess.run(
        [sys.executable, "-ISB", str(script)],
        env=env,
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    fields = out.read_text(encoding="utf-8")
    assert "godot_hits=1" in fields and "godot_packs=1" in fields
    assert "pipe.pck_forbidden" in result.stdout
    assert all(
        s not in fields + result.stdout + result.stderr for s in ("Private.pck", "Secret.tscn")
    )
