"""The wheel demo must never bind the caller's project or install directory."""

import os
import shutil
import sys
from pathlib import Path

import pytest

from steampilot import cli, demo, mcp_server, project
from steampilot.common import CONFIG, safe


def test_demo_is_private_per_session_and_cleans_up():
    with demo.sample_project() as root:
        assert project.read(root)["sample"]
        assert {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == set(
            demo.FILES
        )
        (root / CONFIG).write_bytes(b"changed")
        with demo.sample_project() as other:
            assert other != root
            assert project.read(other)["sample"]
        assert not other.exists()
    assert not root.exists()


def test_demo_survives_installer_hardlinks_but_project_guard_is_unchanged(tmp_path, monkeypatch):
    bundle = tmp_path / "inputs"
    shutil.copytree(demo._source(), bundle)
    target = bundle / CONFIG
    try:
        (tmp_path / "cache").hardlink_to(target)
    except OSError:
        pytest.skip("Hardlinks unavailable")
    monkeypatch.setattr(demo, "_source", lambda: bundle)
    with pytest.raises(ValueError):
        safe(bundle, CONFIG)
    with demo.sample_project() as root:
        assert safe(root, CONFIG).stat().st_nlink == 1
        assert project.read(root)["sample"]
        assert not os.path.samefile(root / CONFIG, target)


def test_demo_normalizes_crlf_and_ignores_extra_files(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    shutil.copytree(demo._source(), bundle)
    config = bundle / CONFIG
    config.write_bytes(config.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    (bundle / ".steampilot").mkdir()
    (bundle / ".steampilot" / "private").write_text("not for the demo")
    (bundle / "reports" / "extra.csv").touch()
    monkeypatch.setattr(demo, "_source", lambda: bundle)
    with demo.sample_project() as root:
        assert project.read(root)["sample"]
        assert not (root / ".steampilot").exists()
        assert not (root / "reports" / "extra.csv").exists()


@pytest.mark.parametrize("kind", ["report", "bad_config", "oversized", "link", "missing"])
def test_incomplete_or_modified_demo_is_not_served(tmp_path, monkeypatch, kind):
    bundle = tmp_path / "bundle"
    shutil.copytree(demo._source(), bundle)
    monkeypatch.setattr(demo, "_source", lambda: bundle)
    file = bundle / "reports" / "sales.csv"
    if kind == "report":
        file.write_text("private business data")
    elif kind == "bad_config":
        (bundle / CONFIG).write_text('{"title":"another game"}')
    elif kind == "oversized":
        file.write_bytes(b"a" * 256001)
    elif kind == "link":
        raw = tmp_path / "linked.csv"
        file.rename(raw)
        try:
            file.symlink_to(raw)
        except OSError:
            pytest.skip("Link creation unavailable")
    else:
        file.unlink()
    with pytest.raises(ValueError), demo.sample_project():
        pytest.fail("Modified demo should not be served")


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--project", "."],
        ["--builder"],
        ["--control"],
        ["--online"],
        ["--partner-read"],
        ["--store-backend"],
    ],
)
def test_demo_refuses_external_and_custom_bindings(monkeypatch, bad_args):
    monkeypatch.setattr(sys, "argv", ["steampilot-mcp", "--demo", *bad_args])
    monkeypatch.setattr(
        cli, "execute", lambda ns: pytest.fail("Must fail before opening a project")
    )
    with pytest.raises(SystemExit) as error:
        cli.server_main()
    assert error.value.code == 2


def test_demo_ignores_environment_and_always_cleans_up_on_error(tmp_path, monkeypatch):
    seen = []

    class Stub:
        def run(self, transport):
            assert transport == "stdio"
            raise RuntimeError("transport closed")

    def start(space, *, store_link):
        seen.append(space.root)
        assert space.readonly and space.sample() and not space.online
        assert not space.partner_read and not space.builder and not space.control
        assert store_link is None
        return Stub()

    monkeypatch.setattr(mcp_server, "make_server", start)
    monkeypatch.setenv("STEAMPILOT_PROJECT", str(tmp_path / "not-a-game"))
    monkeypatch.setattr(sys, "argv", ["steampilot-mcp", "--demo", "--readonly"])
    with pytest.raises(SystemExit) as exc:
        cli.server_main()
    assert exc.value.code == 2 and len(seen) == 1 and not seen[0].exists()
    assert not list(tmp_path.iterdir())


def test_explicit_project_and_env_still_work_outside_demo(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "execute", lambda ns: seen.append(ns.project))
    monkeypatch.setenv("STEAMPILOT_PROJECT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["steampilot-mcp"])
    cli.server_main()
    monkeypatch.setattr(sys, "argv", ["steampilot-mcp", "--project", "."])
    cli.server_main()
    assert seen == [tmp_path, Path(".")]
