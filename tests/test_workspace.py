"""Local trust boundary and engine/hand-off behavior."""

import json
import shutil
from pathlib import Path

import pytest

from steampilot import project
from steampilot.common import CONFIG, output, safe
from steampilot.service import CLI_EXEC, PUBLIC, WRITES, Workspace


@pytest.fixture
def demo(tmp_path):
    sample = Path(__file__).resolve().parents[1] / "examples" / "demo"
    return shutil.copytree(sample, tmp_path / "cloud", ignore=shutil.ignore_patterns(".steampilot"))


def test_discover_and_initialize(tmp_path):
    (tmp_path / "game.uproject").write_text('{"EngineAssociation":"5.5"}')
    (tmp_path / "project.godot").write_text('config/name="Isles"\n', encoding="utf-8")
    (tmp_path / "steam_appid.txt").write_text("480\n")
    (tmp_path / "ProjectSettings").mkdir()
    (tmp_path / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.2f1")
    (tmp_path / "ProjectSettings/ProjectSettings.asset").write_text("  productName: TestGame\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/skip.exe").write_text("x")
    (tmp_path / "ok.exe").write_text("not an executable")
    info = project.scan(tmp_path)
    assert {i["engine"] for i in info["engines"]} == {"Unreal Engine", "Godot", "Unity"}
    assert info["launchers"] == ["ok.exe"]
    assert info["app_ids"] == [{"app_id": 480, "file": "steam_appid.txt"}]
    project.initialize(tmp_path)
    assert project.read(tmp_path)["app_id"] == 0


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "//server/share",
        "C:\\file.txt",
        "sub/../name",
        ".git/config",
        "sub/.env",
        "/tmp/evil",
        "foo:bar",
        "foo\0",
    ],
)
def test_boundaries(tmp_path, path):
    with pytest.raises(ValueError):
        safe(tmp_path, path)


def test_prevent_link_writes(tmp_path):
    (tmp_path / "raw").mkdir()
    try:
        (tmp_path / ".steampilot").symlink_to(tmp_path / "raw", target_is_directory=True)
    except OSError:
        pytest.skip("No symlinks on this host")
    with pytest.raises(ValueError):
        output(tmp_path, "x")
    assert not list((tmp_path / "raw").iterdir())


@pytest.mark.parametrize(
    "key",
    ["publisher_api_key", "steamPassword", "steam_refresh_token", "authorization", "private_key"],
)
def test_refuse_keys_even_in_nested_objects(key):
    with pytest.raises(ValueError, match="凭据"):
        project.validate({"title": "T", "store": {"assets": {key: "TEST"}}})


def test_config_rejects_typos_and_duplicate_keys():
    with pytest.raises(ValueError):
        project.parse('{"title":"T","ap_id":123}')
    with pytest.raises(ValueError):
        project.parse('{"title":"T","title":"A"}')


def test_report_escapes_and_handoff_limits(demo):
    ws = Workspace(demo)
    existing = ws.run("workspace")
    cfg = existing["config"]
    cfg.update(title="<script>neverRun()</script>", notes="private-only")
    cfg["build"]["store_depots"] = [991]
    ws.run("save", config=cfg, base=existing["revision"])
    result = ws.run("report")
    text = (demo / result["paths"][0]).read_text(encoding="utf8")
    assert "&lt;script&gt;" in text and "<script>" not in text
    assert "project.packages" in text
    kit = ws.run("handoff")
    for f in kit["files"]:
        assert "private-only" not in (demo / kit["directory"] / f).read_text(encoding="utf8")
    assert "english/short.txt" in kit["files"]
    assert not any(n.endswith((".exe", ".bin", ".csv")) for n in kit["files"])


def test_access_modes_and_publisher_binding(monkeypatch, demo):
    assert not Workspace(demo, readonly=True).enabled() & (PUBLIC | WRITES | CLI_EXEC)
    assert not Workspace(demo, online=True).enabled() & CLI_EXEC
    for key in ("STEAMPILOT_APP_ID", "STEAMPILOT_SERVER", "STEAM_PUBLISHER_KEY"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError):
        Workspace(demo, partner_read=True)
    monkeypatch.setenv("STEAMPILOT_APP_ID", "42")
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    ws = Workspace(demo, partner_read=True)
    with pytest.raises(ValueError, match="示例"):
        ws.run("partner.builds")
    (demo / CONFIG).write_text(json.dumps({"title": "Test", "app_id": 43}), encoding="utf8")
    with pytest.raises(ValueError, match="授权范围"):
        ws.run("partner.builds")
