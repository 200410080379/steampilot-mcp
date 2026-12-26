"""All SteamCMD calls are intercepted. No Steam install, sign-in or network required."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from steampilot import pipe


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("SteamCMD must never actually run during these tests")

    monkeypatch.setattr(pipe.subprocess, "run", forbidden)


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / "project"
    win = root / "build/windows"
    (win / "data").mkdir(parents=True)
    (win / "Game.exe").write_bytes(b"game")
    (win / "data/one.txt").write_bytes(b"one")
    (win / "data/debug.PDB").write_bytes(b"symbols")
    cfg = {
        "title": "Not a real game",
        "app_id": 1234,
        "kind": "demo",
        "base_app_id": 1233,
        "platforms": ["windows"],
        "build": {
            "depots": [
                {
                    "id": 4567,
                    "platform": "windows",
                    "root": "build/windows",
                    "launch": "Game.exe",
                    "exclude": ["*.pdb"],
                }
            ],
            "branch": "beta",
            "store_depots": [4567],
            "dev_depots": [4567],
            "demo_forbidden": ["Full/*"],
            "source_vdf": "",
            "previous_manifest": "",
        },
    }
    return root.resolve(), cfg


def codes(issues):
    return {i["code"] for i in issues}


def test_empty_optional_defaults_do_not_claim_package_verification(sample):
    root, cfg = sample
    cfg["build"].update(store_depots=[], dev_depots=[], preview_listing="")
    findings = pipe.audit(root, cfg)
    assert codes(findings) == {"pipe.packages"}
    assert {i["level"] for i in findings} == {"manual"}
    assert not (root / ".steampilot").exists()
    cfg["build"]["dev_depots"] = [4567, 9012]
    assert "pipe.package_mismatch" in codes(pipe.audit(root, cfg))


def test_inventory_and_diff(sample):
    root, cfg = sample
    first = pipe.run(root, cfg, "manifest")
    assert first["ok"] and first["file_count"] == 2 and first["bytes"] == 7
    assert first["digest"] == pipe.run(root, cfg, "manifest")["digest"]
    assert first["manifest"]["depots"][0]["excluded"] == ["data/debug.PDB"]
    assert first["manifest"] == json.loads((root / first["path"]).read_text())
    win = root / "build/windows"
    (win / "Game.exe").write_bytes(b"GAME")
    (win / "data/one.txt").unlink()
    (win / "new.txt").write_bytes(b"new")
    diff = pipe.run(root, cfg, "compare", previous=first["path"])
    assert diff["added"] == ["4567/new.txt"]
    assert diff["removed"] == ["4567/data/one.txt"]
    assert diff["changed"] == ["4567/Game.exe"]
    assert first["digest"] != diff["digest"]
    cfg["build"]["previous_manifest"] = first["path"]
    assert "pipe.removed" in codes(pipe.audit(root, cfg))
    assert not pipe.run(root, cfg, "manifest")["ok"]


@pytest.mark.parametrize("branch", ["public", "Default", "-", "+quit", 'a"\n"Local" "1', "../beta"])
def test_invalid_branch_rejected(sample, branch):
    root, cfg = sample
    cfg["build"]["branch"] = branch
    assert "pipe.branch" in codes(pipe.audit(root, cfg))
    assert not pipe.run(root, cfg, "vdf")["ok"]


def test_demo_forbidden_and_explicit_removal(sample):
    root, cfg = sample
    full = root / "build/windows/Full/deep"
    full.mkdir(parents=True)
    (full / "bonus.pak").write_bytes(b"extra")
    assert "pipe.demo_forbidden" in codes(pipe.audit(root, cfg))
    cfg["build"]["depots"][0]["exclude"].append("Full/*")
    assert not pipe.audit(root, cfg)
    cfg["base_app_id"] = cfg["app_id"]
    assert "pipe.demo_id" in codes(pipe.audit(root, cfg))


def test_launcher_and_platform_mapping(sample):
    root, cfg = sample
    cfg["platforms"].append("linux")
    cfg["build"]["depots"][0]["exclude"].append("Game.exe")
    assert {"pipe.launch", "pipe.launch_missing"} <= codes(pipe.audit(root, cfg))
    cfg["build"]["depots"].append(dict(cfg["build"]["depots"][0]))
    assert "pipe.depot_id" in codes(pipe.audit(root, cfg))


def test_macos_bundle(sample):
    root, cfg = sample
    cfg["platforms"].append("macos")
    cfg["build"]["store_depots"].append(4568)
    cfg["build"]["dev_depots"].append(4568)
    exe = root / "build/mac/Game.app/Contents/MacOS/Game"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"mac")
    exe.chmod(0o755)
    cfg["build"]["depots"].append(
        {"id": 4568, "platform": "macos", "root": "build/mac", "launch": "Game.app"}
    )
    result = pipe.run(root, cfg, "manifest")
    assert result["ok"] and "pipe.bundle" in codes(result["issues"])


@pytest.mark.parametrize(
    "name", ["steam_appid.txt", ".env.local", "ssfn123", "secret.pem", "config.vdf"]
)
def test_private_files_blocked(sample, name):
    root, cfg = sample
    (root / "build/windows" / name).write_bytes(b"private")
    result = pipe.run(root, cfg, "manifest")
    assert not result["ok"] and "pipe.sensitive" in codes(result["issues"])
    assert "private" not in json.dumps(result)


def test_hardlinks_and_symlinks(sample):
    root, cfg = sample
    link = root / "build/windows/link.bin"
    target = root.parent / "file"
    target.write_text("do not read")
    link.hardlink_to(target)
    assert not pipe.run(root, cfg, "manifest")["ok"]
    link.unlink()
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Host cannot create symlinks")
    assert "pipe.link" in codes(pipe.audit(root, cfg))


def test_manifest_export_read_only_csv(sample):
    root, cfg = sample
    path = root / "preview.csv"
    cfg["build"]["preview_listing"] = path.name
    path.write_text("depot_id,path,size\n4567,Game.exe,4\n4567,data\\one.txt,3\n")
    assert not pipe.audit(root, cfg)
    path.write_text("depot_id,path,size\n4567,Game.exe,3\n4568,data/one.txt,3\n")
    review = pipe.run(root, cfg, "manifest")
    assert not review["ok"]
    assert review["preview_diff"] == {
        "missing": ["4567/data/one.txt"],
        "unexpected": ["4568/data/one.txt"],
        "size_mismatch": ["4567/Game.exe"],
    }
    path.write_text("depot_id,path,size\n4567,../bad,1\n")
    assert "pipe.invalid" in codes(pipe.audit(root, cfg))


def test_realistic_vdf_paths_and_external_depot(sample):
    root, cfg = sample
    scripts = root / "scripts"
    scripts.mkdir()
    (scripts / "app.vdf").write_text(r"""
    "AppBuild" {
        "AppID" "1234" // a comment
        "ContentRoot" "..\build\windows\"
        "SetLive" "beta"
        "Depots" { "4567" "depot.vdf" }
    }""")
    dep = scripts / "depot.vdf"
    dep.write_text("""DepotBuild {
        DepotID 4567
        FileMapping { LocalPath "*.exe" DepotPath "." }
        FileMapping { LocalPath "data/*" DepotPath "data" Recursive 1 }
        FileExclusion "*.pdb"
        FileExclusion "*.tmp"
    }""")
    inspected = pipe.run(root, cfg, "inspect", vdf="scripts/app.vdf")
    assert inspected["ok"] and inspected["script"]["depots"][0]["mapping_count"] == 2
    cfg["build"]["source_vdf"] = "scripts/app.vdf"
    assert not pipe.audit(root, cfg)
    dep.write_text(
        'DepotBuild { DepotID 8888 FileMapping { LocalPath "*" Recursive 1 } FileExclusion "*.exe" }'
    )
    assert {"pipe.vdf_id", "pipe.vdf_exclude", "pipe.vdf_launch"} <= codes(pipe.audit(root, cfg))


def test_import_rejects_wrong_target_and_outside_references(sample):
    root, cfg = sample
    app = root / "app.vdf"
    app.write_text("AppBuild { AppID 2345 SetLive public Depots { 4568 { } } }")
    parsed = pipe.run(root, cfg, "inspect", vdf=app.name)
    assert {"pipe.vdf_app", "pipe.vdf_branch", "pipe.vdf_depots"} <= codes(parsed["issues"])
    app.write_text('AppBuild { AppID 1234 Depots { 4567 "../elsewhere.vdf" } }')
    assert not pipe.run(root, cfg, "inspect", vdf=app.name)["ok"]


@pytest.mark.parametrize(
    "text", ["", "AppBuild {", "#include x", "K 1 k 2", 'K "oops', "K { D }", "K x }"]
)
def test_vdf_invalid_syntax(text):
    with pytest.raises(ValueError):
        pipe.parse_vdf(text)


def fake_opts(root):
    exe = root.parent / "steamcmd.exe"
    exe.write_bytes(b"not an executable")
    exe.chmod(0o700)
    return {"account": "demo_builder", "steamcmd": str(exe)}


def test_upload_is_explicit_and_invalidated_by_changes(sample):
    root, cfg = sample
    opts = fake_opts(root)
    review = pipe.run(root, cfg, "manifest")
    token = review["upload_confirmation"]
    assert not pipe.run(root, cfg, "upload", **opts)["ok"]
    assert not pipe.run(root, cfg, "upload", **opts, confirm=review["digest"])["ok"]
    assert not pipe.run(root, cfg, "upload", **opts, confirm=token, password="bad")["ok"]
    cfg["build"]["branch"] = "preview"
    assert not pipe.run(root, cfg, "upload", **opts, confirm=token)["ok"]
    cfg["build"]["branch"] = "beta"
    (root / "build/windows/Game.exe").write_bytes(b"edit")
    assert not pipe.run(root, cfg, "upload", **opts, confirm=token)["ok"]


@pytest.mark.parametrize("mode", ["preview", "upload"])
def test_isolated_execution(sample, monkeypatch, mode):
    root, cfg = sample
    opts = fake_opts(root)
    cfg["title"] = 'ignored" +quit'
    m = pipe.run(root, cfg, "manifest")
    token = m["digest"] if mode == "preview" else m["upload_confirmation"]
    seen = []

    def simulate(args, **kw):
        assert kw["shell"] is False and args[-1] == "+quit"
        assert args[args.index("+login") + 1] == "demo_builder"
        script = Path(args[args.index("+run_app_build") + 1])
        assert not script.is_relative_to(root)
        seen.append(script)
        app = pipe.parse_vdf(script.read_text())["appbuild"]
        assert app["appid"] == "1234" and "ignored" not in app["desc"]
        tree = script.parent / "content/4567"
        assert (tree / "Game.exe").read_bytes() == b"game"
        assert (tree / "data/one.txt").read_bytes() == b"one"
        assert not (tree / "data/debug.PDB").exists()
        if mode == "preview":
            assert app["preview"] == "1" and "setlive" not in app
            (script.parent / "output/4567.manifest").write_bytes(b"snapshot")
        else:
            assert "preview" not in app and app["setlive"] == "beta"
            kw["stdout"].write(b"Success! AppID 1234 build complete (BuildID 98765).\n")
        kw["stdout"].write(b"never-echo-me")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(pipe.subprocess, "run", simulate)
    result = pipe.run(root, cfg, mode, **opts, confirm=token)
    assert result["ok"] and len(seen) == 1 and not seen[0].exists()
    assert "never-echo-me" not in json.dumps(result)
    if mode == "preview":
        assert (root / result["artifacts"][0]).read_bytes() == b"snapshot"
    else:
        assert result["build_id"] == 98765


def test_exit_zero_alone_does_not_prove_success(sample, monkeypatch):
    root, cfg = sample
    cfg["build"]["branch"] = ""
    opts = fake_opts(root)
    token = pipe.run(root, cfg, "manifest")["upload_confirmation"]
    assert token.startswith("UPLOAD:1234:-:")

    def no_proof(*args, **kwargs):
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(pipe.subprocess, "run", no_proof)
    result = pipe.run(root, cfg, "upload", **opts, confirm=token)
    assert not result["ok"] and result["status"] == "unknown"


def test_exported_preview_roundtrip(sample):
    root, cfg = sample
    result = pipe.run(root, cfg, "vdf")
    assert result["ok"]
    assert '"FileExclusion" "*.pdb"' in result["vdf"]
    assert "SetLive" not in result["vdf"]
    assert '"LocalPath" "4567/*"' in result["staged_vdf"]
    file = root / "review.vdf"
    file.write_text(result["vdf"])
    inspected = pipe.run(root, cfg, "inspect", vdf=file.name)
    assert inspected["ok"] and inspected["script"]["preview"]


def test_no_steamcmd_for_sample_even_when_confirmed(sample):
    root, cfg = sample
    cfg["sample"] = True
    opts = fake_opts(root)
    m = pipe.run(root, cfg, "manifest")
    assert not pipe.run(root, cfg, "upload", **opts, confirm=m["upload_confirmation"])["ok"]


def test_reject_untrusted_command_and_changed_staging(sample, monkeypatch):
    root, cfg = sample
    opts = fake_opts(root)
    m = pipe.run(root, cfg, "manifest")
    token = m["upload_confirmation"]
    (root / "steamcmd.exe").write_bytes(b"local")
    (root / "steamcmd.exe").chmod(0o755)
    assert not pipe.run(
        root,
        cfg,
        "upload",
        steamcmd=str(root / "steamcmd.exe"),
        account="local_builder",
        confirm=token,
    )["ok"]
    assert not pipe.run(
        root, cfg, "preview", steamcmd=opts["steamcmd"], account="+quit", confirm=m["digest"]
    )["ok"]

    original = pipe._read_file

    def mutate(path, copy_to, **kwargs):
        if copy_to is not None and path.name == "Game.exe":
            path.write_bytes(b"edit")
        return original(path, copy_to, **kwargs)

    monkeypatch.setattr(pipe, "_read_file", mutate)
    assert not pipe.run(root, cfg, "upload", **opts, confirm=token)["ok"]


def test_dont_publish_spacewar_and_block_missing_launch_depot(sample):
    root, cfg = sample
    cfg["app_id"] = 480
    cfg["build"]["store_depots"] = [9999]
    assert not pipe.run(root, cfg, "manifest")["ok"]
    cfg["build"]["store_depots"] = [4567]
    manifest = pipe.run(root, cfg, "manifest")
    assert manifest["ok"]
    result = pipe.run(
        root, cfg, "upload", **fake_opts(root), confirm=manifest["upload_confirmation"]
    )
    assert not result["ok"] and "480" in result["issues"][0]["message"]


def test_windows_paths_and_unc(sample):
    root, cfg = sample
    depot = cfg["build"]["depots"][0]
    depot["root"] = r"build\windows"
    assert pipe.run(root, cfg, "manifest")["ok"]
    for path in [r"C:\Program Files", r"\\server\share", r"..\escape", "C:temp", "build//windows"]:
        depot["root"] = path
        assert not pipe.run(root, cfg, "manifest")["ok"]
