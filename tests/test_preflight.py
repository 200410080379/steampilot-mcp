"""One real exported directory, with no Steam installation or startup script."""

import asyncio
import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from steampilot import pipe
from steampilot.mcp_server import make_server
from steampilot.preflight import check_build
from steampilot.service import Workspace

BASE = Path(__file__).resolve().parents[1]
OPTS = {"directory": "build folder", "platform": "windows", "launch": "Game.exe"}
POINTER = (
    b"version https://git-lfs.github.com/spec/v1\n" + b"oid sha256:" + b"9" * 64 + b"\nsize 700\n"
)


@pytest.fixture()
def payload(tmp_path):
    folder = tmp_path / OPTS["directory"]
    (folder / "Data").mkdir(parents=True)
    (folder / "Game.exe").write_bytes(b"game")
    (folder / "Data" / "demo.pck").write_bytes(b"level")
    return folder


def check(folder, **kw):
    return check_build(folder.parent, **{**OPTS, **kw})


def snapshot(folder):
    return {f.relative_to(folder): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def test_direct_check_ignores_config_and_never_starts_game(payload, monkeypatch):
    (payload.parent / "steam-pilot.json").write_bytes(b"malformed")
    (payload.parent / "build.vdf").write_bytes(b"invalid")
    original = snapshot(payload.parent)

    def disallow(*args, **kwargs):
        pytest.fail("Unexpected external command")

    monkeypatch.setattr(subprocess, "Popen", disallow)
    result = check(payload, required=["Data/demo.pck"], forbidden=["Full/*"])
    assert result["grade"] == "local_checks_clear"
    assert result["external_effect"] == "none" and result["scope"] == "exported_files_only"
    assert result["bytes"] == 9 and result["files"] == 2
    assert result["digest"] is None
    assert "game_launch" in result["unverified"] and "steamworks_status" in result["unverified"]
    assert snapshot(payload.parent) == original
    assert not (payload.parent / ".steampilot").exists()


def test_parity_with_configured_depot_and_known_sample():
    root = BASE / "examples" / "demo"
    direct = check_build(
        root,
        directory="payload/windows",
        platform="windows",
        launch="SkyParcel.bin",
        forbidden=["FULL/*"],
        required=["Routes/harbor.txt"],
    )
    configured = Workspace(root, readonly=True).run("check")

    def errors(items):
        return {
            (i["code"], i["path"])
            for i in items
            if i["level"] == "error" and i["code"].startswith("pipe.")
        }

    assert (
        errors(direct["issues"])
        == errors(configured["issues"])
        == {("pipe.demo_forbidden", "payload/windows/Full/storm.txt")}
    )
    assert not direct["ok"]


def test_missing_or_empty_files_and_case_mismatch(payload):
    (payload / "Empty").touch()
    result = check(payload, launch="game.exe", required=["Gone", "Empty", "Gone", "data/demo.pck"])
    assert result["grade"] == "blocked"
    assert result["rules"] == {
        "pipe.launch_missing": 1,
        "pipe.required_empty": 1,
        "pipe.required_missing": 2,
    }
    (payload / "Game.exe").write_bytes(b"")
    assert check(payload)["rules"] == {"pipe.launch_empty": 1}


@pytest.mark.parametrize(
    "file", ["steam_appid.txt", "ssfn000", ".env", "config.vdf", "private.pem", "loginusers.vdf"]
)
def test_development_files_block_an_otherwise_valid_build(payload, file):
    (payload / "Data" / file).write_bytes(b"private test fixture")
    result = check(payload, fingerprint=True)
    assert result["rules"] == {"pipe.sensitive": 1}
    assert result["digest"] is None and result["files"] == 2
    assert "private test fixture" not in json.dumps(result)


@pytest.mark.parametrize(
    "pointer",
    [
        POINTER,
        POINTER.rstrip(),
        POINTER.replace(b"\n", b"\r\n"),
        POINTER.replace(b"oid ", b"ext-0-sample sha256:" + b"2" * 64 + b"\noid "),
    ],
)
def test_lfs_pointer_blocks_fingerprinting_and_steam_manifest(payload, pointer):
    (payload / "Data" / "demo.pck").write_bytes(pointer)
    assert check(payload)["rules"] == {"pipe.lfs_pointer": 1}
    assert check(payload, fingerprint=True)["digest"] is None
    cfg = {
        "kind": "game",
        "platforms": ["windows"],
        "app_id": 725,
        "build": {
            "depots": [
                {"id": 726, "platform": "windows", "root": payload.name, "launch": "Game.exe"}
            ]
        },
    }
    report = pipe.run(payload.parent, cfg, "manifest")
    assert not report["ok"]
    assert "pipe.lfs_pointer" in [i["code"] for i in report["issues"]]
    assert "upload_confirmation" not in report


@pytest.mark.parametrize(
    "contents",
    [
        b"q" * 120,
        b"q" * 1024,
        POINTER + b"extra line",
        b"sample\n" + POINTER,
        POINTER.replace(b"oid", b"text"),
    ],
)
def test_ordinary_small_files_are_hashed_in_full(payload, contents):
    file = payload / "Data" / "demo.pck"
    file.write_bytes(contents)
    result = check(payload, fingerprint=True)
    assert result["ok"] and len(result["digest"]) == 64
    assert result["bytes"] == 4 + len(contents)
    file.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
    assert result["digest"] != check(payload, fingerprint=True)["digest"]


def test_payload_id_changes_with_content_launch_path_platform_and_spelling(payload):
    other = payload.parent / "other"
    shutil.copytree(payload, other)
    baseline = check(payload, fingerprint=True)["digest"]
    assert check(other, directory="other", expected_digest=baseline.upper())["digest_verified"]
    os.utime(payload / "Game.exe", (1000000000, 1000000000))
    assert check(payload, expected_digest=baseline)["digest_verified"]
    assert check(payload, launch="Data/demo.pck", fingerprint=True)["digest"] != baseline
    assert check(payload, platform="linux", fingerprint=True)["digest"] != baseline
    (payload / "Data" / "demo.pck").rename(payload / "Data" / "demo2.pck")
    assert check(payload, fingerprint=True)["digest"] != baseline
    (payload / "Data" / "demo2.pck").rename(payload / "Data" / "demo.pck")
    (payload / "Data" / "demo.pck").write_bytes(b"other")
    rejected = check(payload, expected_digest=baseline)
    assert rejected["rules"] == {"pipe.payload_changed": 1}
    assert not rejected["digest_verified"] and rejected["digest"] is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_linux_launch_mode_is_checked_and_bound_to_digest(payload):
    (payload / "Game.exe").chmod(0o644)
    original = check(payload, platform="linux", fingerprint=True)
    assert original["grade"] == "needs_review"
    assert original["rules"] == {"pipe.mode": 1}
    (payload / "Game.exe").chmod(0o755)
    result = check(payload, platform="linux", fingerprint=True)
    assert result["grade"] == "local_checks_clear"
    assert result["digest"] != original["digest"]


def test_paged_mcp_findings_cover_all_names_without_echoing_contents(payload):
    for i in range(45):
        (payload / "Data" / f"level-{i}.pck").write_text(
            "private-binary-replacement", encoding="utf-8"
        )
    pages = [check(payload, forbidden=["level-*.pck"], offset=n) for n in (0, 20, 40)]
    assert [p["next_offset"] for p in pages] == [20, 40, None]
    assert all(p["rules"] == {"pipe.demo_forbidden": 45} for p in pages)
    assert len({i["path"] for p in pages for i in p["issues"]}) == 45
    assert "private-binary-replacement" not in json.dumps(pages)


@pytest.mark.parametrize(
    "bad",
    [
        {"directory": "."},
        {"directory": "../build"},
        {"directory": "/tmp"},
        {"directory": "D:\\build"},
        {"directory": ".git"},
        {"launch": "../secret"},
        {"launch": "*.exe"},
        {"launch": "NUL"},
        {"platform": "android"},
        {"required": ["Data/*"]},
        {"forbidden": ["[ab]*"]},
        {"forbidden": ["x"] * 129},
        {"expected_digest": "typo"},
        {"expected_digest": ""},
        {"offset": -1},
        {"fingerprint": "true"},
    ],
)
def test_invalid_requests_fail_closed(payload, bad):
    with pytest.raises(ValueError):
        check(payload, **bad)


def test_symlink_and_hardlink_rules(payload):
    friend = payload.parent / "outside"
    friend.write_text("not part of the build", encoding="utf-8")
    link = payload / "link"
    try:
        link.symlink_to(friend)
    except OSError:
        pytest.skip("No link privileges on this runner")
    assert check(payload)["rules"] == {"pipe.link": 1}
    link.unlink()
    link.hardlink_to(friend)
    with pytest.raises(ValueError):
        check(payload, fingerprint=True)


def test_mcp_can_check_an_uninitialized_project_in_readonly(payload):
    async def verify():
        async with create_connected_server_and_client_session(
            make_server(Workspace(payload.parent, readonly=True))
        ) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            tool = tools["pilot_check_build"]
            assert tool.annotations.readOnlyHint and not tool.annotations.openWorldHint
            assert set(tool.inputSchema["required"]) == set(OPTS)
            response = await client.call_tool(tool.name, {**OPTS, "forbidden": ["Data/*"]})
            assert response.structuredContent["rules"] == {"pipe.demo_forbidden": 1}
            good = await client.call_tool(tool.name, {**OPTS, "fingerprint": True})
            digest = good.structuredContent["digest"]
            follow = await client.call_tool(tool.name, {**OPTS, "expected_digest": digest})
            assert follow.structuredContent["digest_verified"]
            assert (await client.call_tool(tool.name, {**OPTS, "directory": ".."})).isError

    asyncio.run(verify())
    assert not (payload.parent / "steam-pilot.json").exists()
    assert not (payload.parent / ".steampilot").exists()


@pytest.mark.parametrize("fmt", [plistlib.FMT_BINARY, plistlib.FMT_XML])
def test_bundle_helper_cannot_hide_missing_or_empty_entry_point(payload, fmt):
    contents = payload / "Flight.app" / "Contents"
    programs = contents / "MacOS"
    programs.mkdir(parents=True)
    (programs / "AHelper").write_bytes(b"helper")
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Flight"}, fmt=fmt))
    args = {"platform": "macos", "launch": "Flight.app", "fingerprint": True}
    assert check(payload, **args)["rules"] == {"pipe.launch_missing": 1}
    (programs / "Flight").touch()
    assert "pipe.launch_empty" in check(payload, **args)["rules"]
    (programs / "Flight").write_bytes(b"game")
    (programs / "Flight").chmod(0o755)
    result = check(payload, **args)
    assert result["ok"] and result["rules"]["pipe.bundle"] == 1
    assert result["grade"] == "needs_review"


@pytest.mark.parametrize(
    "info",
    [
        b"corrupt",
        b"<plist><dict>",
        b"0" * 1048577,
        plistlib.dumps([]),
        plistlib.dumps({}),
        plistlib.dumps({"CFBundleExecutable": "../overreach"}),
        plistlib.dumps({"CFBundleExecutable": 3}),
    ],
)
def test_invalid_bundle_metadata_cannot_pass_by_fallback(payload, info):
    contents = payload / "Flight.app" / "Contents"
    programs = contents / "MacOS"
    programs.mkdir(parents=True)
    (programs / "Helper").write_bytes(b"helper")
    (contents / "Info.plist").write_bytes(info)
    result = check(payload, platform="macos", launch="Flight.app")
    assert result["rules"] == {"pipe.bundle_metadata": 1}
    assert result["grade"] == "blocked"
