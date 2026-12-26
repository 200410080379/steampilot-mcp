"""Discovery fixtures contain inert bytes, never actual game executables or user projects."""

import json
import subprocess
from copy import deepcopy

import pytest
from PIL import Image

from steampilot import intake, project


@pytest.fixture(autouse=True)
def no_execution(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Intake must not launch games or media tools")

    monkeypatch.setattr(subprocess, "Popen", reject)


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return path


def image(root, name, size, mode="RGB"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size).save(path)
    return path


def test_readonly_multiplatform_intake(tmp_path):
    r = tmp_path
    put(
        r,
        "project.godot",
        '[application]\nconfig/name="Cloud Harbor"\nconfig/features=PackedStringArray("4.5", "Forward Plus")',
    )
    put(r, "build/win/Game.exe", b"MZ-fake")
    put(r, "build/win/UnityCrashHandler64.exe", b"MZ-fake")
    put(r, "build/linux/Game.x86_64", b"\x7fELF-fake")
    put(r, "build/mac/Game.app/Contents/MacOS/Game", bytes.fromhex("cffaedfe"))
    put(
        r,
        "scripts/app_build_123.vdf",
        'AppBuild { AppID 123 Desc "NOT-PUBLIC" Depots { 322 "priv.vdf" } }',
    )
    put(r, "scripts/depot_build.vdf", "DepotBuild { DepotID 322 }")
    put(r, "steam_appid.txt", "480")
    image(r, "marketing/Header_Capsule_920x430.png", (920, 430))
    image(r, "marketing/library_header.png", (920, 430))
    image(r, "screenshots/01.jpg", (1920, 1080))
    put(r, "marketing/trailer.mp4", b"\x00\x00\x00\x18ftypisom")
    put(r, "reports/sales.csv", "Date,Net Units Sold\n2020-01-01,NOT-PUBLIC")
    put(r, "reports/wishlists.tsv", "Date\tWishlist Additions")
    put(r, "reports/preview.csv", "depot_id,path,size")
    put(r, "store/export.json", '{"itemid":"NOT-PUBLIC","languages":{"english":{}}}')
    put(r, "store/description.txt", "NOT-PUBLIC")
    before = {p: p.read_bytes() for p in r.rglob("*") if p.is_file()}
    evidence = intake.discover(r)
    assert evidence["engines"][0]["title"] == "Cloud Harbor"
    assert evidence["engines"][0]["version"] == "4.5"
    assert {item["app_id"] for item in evidence["app_id_hints"]} == {123, 480}
    assert any("AppID" in x for x in evidence["ambiguities"])
    assert {row["kind"] for row in evidence["materials"]} == {
        "sales",
        "wishlists",
        "localization",
        "preview_listing",
        "store_copy",
    }
    assert {row["kind"] for row in evidence["vdfs"]} == {"app", "depot"}
    assert "NOT-PUBLIC" not in str(evidence) and str(r) not in str(evidence)
    original = project.validate({"title": r.name})
    proposal = intake.suggest(r, original)
    assert project.validate(proposal) == proposal
    assert proposal["title"] == "Cloud Harbor" and proposal["platforms"] == [
        "windows",
        "linux",
        "macos",
    ]
    assert [d["launch"] for d in proposal["build"]["depots"]] == [
        "Game.exe",
        "Game.x86_64",
        "Game.app",
    ]
    assert all(d["id"] == 0 for d in proposal["build"]["depots"])
    assert proposal["app_id"] == 0 and proposal["build"]["branch"] == ""
    assert proposal["game_languages"] == original["game_languages"]
    assert proposal["store"]["languages"] == original["store"]["languages"]
    assert not original["build"]["depots"]
    assert proposal["store"]["assets"] == {
        "header": "marketing/Header_Capsule_920x430.png",
        "library_header": "marketing/library_header.png",
    }
    assert proposal["store"]["screenshots"] == ["screenshots/01.jpg"]
    assert proposal["store"]["trailers"] == ["marketing/trailer.mp4"]
    assert before == {p: p.read_bytes() for p in r.rglob("*") if p.is_file()}
    assert not (r / ".steampilot").exists()


def test_unity_product_version_and_export_outside_named_build(tmp_path):
    put(tmp_path, "ProjectSettings/ProjectVersion.txt", "m_EditorVersion: 6000.0.25f1")
    put(
        tmp_path,
        "ProjectSettings/ProjectSettings.asset",
        "  productName: First Trip\n  apiKey: NOT-PUBLIC",
    )
    put(tmp_path, "Library/KeepOut.exe", b"MZ")
    put(tmp_path, "v1/Trip.exe", b"MZ")
    put(tmp_path, "v1/Trip_Data/content.bin", b"data")
    scan = intake.discover(tmp_path)
    assert (
        scan["engines"][0]["engine"] == "Unity" and scan["engines"][0]["version"] == "6000.0.25f1"
    )
    assert scan["suggestions"]["title"] == "First Trip"
    assert scan["suggestions"]["build"]["depots"][0]["root"] == "v1"
    assert "NOT-PUBLIC" not in str(scan) and "KeepOut" not in str(scan)


def test_unreal_bootstrap_and_internal_binary(tmp_path):
    put(tmp_path, "Dock.uproject", '{"EngineAssociation":"5.6"}')
    put(tmp_path, "Windows/Dock.exe", b"MZ")
    put(tmp_path, "Windows/Dock/Binaries/Win64/Dock-Win64-Shipping.exe", b"MZ")
    scan = intake.discover(tmp_path)
    assert scan["engines"][0]["engine"] == "Unreal Engine"
    assert scan["engines"][0]["version"] == "5.6"
    assert scan["suggestions"]["build"]["depots"][0]["root"] == "Windows"
    assert {b["confidence"] for b in scan["builds"]} == {"high", "review"}


def test_ambiguous_assets_and_launchers_stay_unassigned(tmp_path):
    image(tmp_path, "marketing/unknown.png", (920, 430))
    image(tmp_path, "marketing/one/main.png", (1232, 706))
    image(tmp_path, "marketing/two/main.png", (1232, 706))
    put(tmp_path, "build/Game.exe", b"MZ")
    put(tmp_path, "build/Alt.exe", b"MZ")
    scan = intake.discover(tmp_path)
    assert not scan["suggestions"]
    assert any("library_header" in item for item in scan["ambiguities"])
    assert any("main" in item for item in scan["ambiguities"])
    assert any("windows" in item for item in scan["ambiguities"])


def test_bad_files_are_not_automatic_choices(tmp_path):
    put(tmp_path, "store/header.png", b"damaged")
    put(tmp_path, "store/trailer.mp4", b"not-a-movie")
    put(tmp_path, "scripts/app.vdf", "#include ../other.vdf")
    put(tmp_path, "build/windows/X.exe", b"not-an-exe")
    image(tmp_path, "screenshots/low.jpg", (960, 540))
    image(tmp_path, "store/library_logo.png", (1280, 720))
    scan = intake.discover(tmp_path)
    assert not scan["suggestions"]
    assert scan["vdfs"][0]["kind"] == "unknown"
    for group in ("assets", "trailers", "screenshots", "builds"):
        assert scan[group] and all(x["confidence"] == "review" for x in scan[group])


def test_existing_values_and_languages_not_replaced(tmp_path):
    put(tmp_path, "project.godot", 'config/name="Other title"')
    put(tmp_path, "dist/App.AppImage", b"\x7fELF")
    image(tmp_path, "store/header.png", (920, 430))
    image(tmp_path, "store/vertical.png", (748, 896))
    image(tmp_path, "screenshots/one.png", (1920, 1080))
    cfg = project.validate(
        {
            "title": tmp_path.name,
            "app_id": 101,
            "confirmed": ["access"],
            "game_languages": ["german"],
            "store": {"assets": {"header": "approved.png"}, "screenshots": ["old.png"]},
        }
    )
    before = deepcopy(cfg)
    put(tmp_path, "steam-pilot.json", json.dumps(cfg))
    proposal = intake.suggest(tmp_path, cfg)
    assert before == cfg
    before["store"]["assets"]["vertical"] = "store/vertical.png"
    assert proposal == before


def test_linux_only_untitled_new_project(tmp_path):
    put(tmp_path, "Exports/Linux/Game.AppImage", b"\x7fELF")
    proposal = intake.suggest(tmp_path, {"title": "User title"})
    assert proposal["platforms"] == ["linux"] and proposal["title"] == "User title"


def test_multiple_projects_and_overlapping_builds(tmp_path):
    put(tmp_path, "A/project.godot", 'config/name="First"')
    put(tmp_path, "B/Second.uproject", "{}")
    put(tmp_path, "build/Game.exe", b"MZ")
    put(tmp_path, "build/Game.x86_64", b"\x7fELF")
    findings = intake.discover(tmp_path)
    assert "title" not in findings["suggestions"] and "build" not in findings["suggestions"]
    assert len(findings["ambiguities"]) >= 2


def test_sensitive_and_linked_paths_are_neither_probed_nor_disclosed(tmp_path):
    root = tmp_path / "game"
    put(root, "build/Game.exe", b"MZ")
    put(root, "build/.env", "do not read")
    put(root, ".git/project.godot", 'config/name="NOT-PUBLIC"')
    put(root, "secrets/NOT-PUBLIC.exe", b"MZ")
    put(root, "reports/steam_password_NOT-PUBLIC.csv", "Date,Revenue")
    put(root, "credentials/steam_appid.txt", "123")
    outside = put(tmp_path, "external/project.godot", 'config/name="NOT-PUBLIC"')
    (root / "project.godot").hardlink_to(outside)
    try:
        (root / "external").symlink_to(outside.parent, target_is_directory=True)
    except OSError:
        pass
    scan = intake.discover(root)
    assert not scan["engines"] and not scan["materials"] and not scan["app_id_hints"]
    assert "NOT-PUBLIC" not in json.dumps(scan)
    assert scan["stats"]["skipped"] >= 5
    assert "build" not in scan["suggestions"]


@pytest.mark.parametrize(
    "limit", ["_MAX_ENTRIES", "_MAX_PROBES", "_MAX_BYTES", "_MAX_IMAGES", "_MAX_ROWS"]
)
def test_truncation_disables_auto_mapping(tmp_path, monkeypatch, limit):
    put(tmp_path, "project.godot", 'config/name="One"')
    image(tmp_path, "header.png", (920, 430))
    image(tmp_path, "main.png", (1232, 706))
    monkeypatch.setattr(intake, limit, 1)
    scan = intake.discover(tmp_path)
    assert scan["truncated"] and not scan["suggestions"]
    assert scan["stats"]["entries"] <= intake._MAX_ENTRIES
    assert scan["stats"]["bytes_read"] <= intake._MAX_BYTES
    assert scan["stats"]["probes"] <= intake._MAX_PROBES


def test_large_documents_are_skipped(tmp_path):
    put(tmp_path, "project.godot", 'config/name="Ignored"\n' + "x" * 512_001)
    scan = intake.discover(tmp_path)
    assert scan["stats"]["oversized"] == 1 and scan["stats"]["bytes_read"] == 0
    assert "title" not in scan["suggestions"]


def test_script_and_unresolved_bundle_require_manual_choice(tmp_path):
    put(tmp_path, "build/Linux/Launcher.sh", "#!/bin/sh\nNOT-PUBLIC")
    put(tmp_path, "build/Mac/Test.app/Contents/Info.plist", "NOT-PUBLIC")
    result = intake.discover(tmp_path)
    assert {b["platform"] for b in result["builds"]} == {"linux", "macos"}
    assert all(b["confidence"] == "review" for b in result["builds"])
    assert not result["suggestions"] and "NOT-PUBLIC" not in str(result)


def test_development_appid_file_is_only_a_hint(tmp_path):
    put(tmp_path, "exports/Demo.exe", b"MZ")
    put(tmp_path, "exports/steam_appid.txt", "123")
    scan = intake.discover(tmp_path)
    assert scan["app_id_hints"][0]["app_id"] == 123
    assert scan["builds"][0]["confidence"] == "review" and not scan["suggestions"]
