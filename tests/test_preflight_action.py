"""Exercise the action as a separate isolated Python process without dependencies."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preflight_action.py"


@pytest.fixture()
def workspace(tmp_path):
    export = tmp_path / "Private build"
    export.mkdir()
    (export / "Unannounced.exe").write_bytes(b"test-launch-file")
    (tmp_path / "json.py").write_text("raise Exception('caller code executed')", encoding="utf-8")
    (tmp_path / "sitecustomize.py").write_text("print('caller code executed')", encoding="utf-8")
    return tmp_path


def invoke(workspace, **values):
    out = workspace / "runner-output"
    out.write_bytes(b"")
    settings = {
        "PILOT_DIR": "Private build",
        "PILOT_OS": "windows",
        "PILOT_LAUNCH": "Unannounced.exe",
        "PILOT_FINGERPRINT": "false",
        "PILOT_GATE": "error",
        "PILOT_GODOT_FORBIDDEN": "",
        "PILOT_EXPECTED": "",
        "PILOT_FORBIDDEN": "",
        "PILOT_REQUIRED": "",
    }
    env = {
        **os.environ,
        **settings,
        **values,
        "PYTHONPATH": str(workspace),
        "GITHUB_WORKSPACE": str(workspace),
        "GITHUB_OUTPUT": str(out),
        "STEAM_PUBLISHER_KEY": "credential-sentinel",
        "STEAMPILOT_SERVER": "1",
    }
    result = subprocess.run(
        [sys.executable, "-ISB", str(SCRIPT)],
        check=False,
        env=env,
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )
    fields = out.read_text(encoding="utf-8").splitlines()
    outputs = dict(field.split("=", 1) for field in fields)
    combined = result.stdout + result.stderr + "\n".join(fields)
    for secret in (
        "Unannounced",
        "Private build",
        "credential-sentinel",
        "caller code executed",
        str(workspace),
        "Confidential",
        "Traceback",
        "INJECTED",
    ):
        assert secret not in combined
    return result.returncode, outputs


def test_works_without_configuration_and_returns_only_aggregate_fields(workspace):
    code, report = invoke(workspace)
    assert code == 0
    assert report == {
        "grade": "local_checks_clear",
        "errors": "0",
        "warnings": "0",
        "manual": "0",
        "files": "1",
        "godot_packs": "0",
        "godot_hits": "0",
        "bytes": str(len(b"test-launch-file")),
        "rules": "",
        "digest": "",
    }
    assert not (workspace / ".steampilot").exists()
    assert not (workspace / "steam-pilot.json").exists()


def test_action_gates_missing_resources_forbidden_files_and_sensitive_data(workspace):
    build = workspace / "Private build"
    (build / "Confidential").mkdir()
    (build / "Confidential" / "Map.pak").write_bytes(b"private")
    (build / "private.pem").write_bytes(b"credential-sentinel")
    req = {
        "PILOT_FORBIDDEN": "\r\nConfidential/*\r\nOther/*\r\n",
        "PILOT_REQUIRED": "Unannounced.exe\nMissing.pck",
        "PILOT_FINGERPRINT": "true",
    }
    code, report = invoke(workspace, **req)
    assert code == 1 and report["grade"] == "blocked"
    assert report["rules"] == "pipe.demo_forbidden,pipe.required_missing,pipe.sensitive"
    assert report["errors"] == "3" and report["digest"] == ""
    code, relaxed = invoke(workspace, **req, PILOT_GATE="never")
    assert code == 0 and relaxed == report


def test_warning_policy(workspace):
    (workspace / "Private build" / "Confidential.pdb").write_bytes(b"debug")
    assert invoke(workspace)[0] == 0
    code, out = invoke(workspace, PILOT_GATE="warning")
    assert code == 1 and out["grade"] == "needs_review" and out["warnings"] == "1"


def test_fingerprint_can_guard_a_later_step(workspace):
    code, report = invoke(workspace, PILOT_FINGERPRINT="true")
    assert code == 0 and len(report["digest"]) == 64
    assert invoke(workspace, PILOT_EXPECTED=report["digest"]) == (0, report)
    (workspace / "Private build" / "Unannounced.exe").write_bytes(b"other")
    code, out = invoke(workspace, PILOT_EXPECTED=report["digest"])
    assert code == 1 and out["rules"] == "pipe.payload_changed" and out["digest"] == ""


@pytest.mark.parametrize(
    "params",
    [
        {"PILOT_DIR": "../Confidential"},
        {"PILOT_OS": "windows\nINJECTED=value"},
        {"PILOT_DIR": "Missing"},
        {"PILOT_GATE": "false"},
        {"PILOT_FINGERPRINT": "tru"},
        {"PILOT_FORBIDDEN": "[INJECTED]"},
        {"PILOT_EXPECTED": "::warning::INJECTED"},
        {"PILOT_REQUIRED": "secret/*"},
    ],
)
def test_invalid_setup_always_fails_even_in_advisory_mode(workspace, params):
    code, out = invoke(workspace, **{"PILOT_GATE": "never", **params})
    assert code == 2 and out == {"grade": "invalid"}
