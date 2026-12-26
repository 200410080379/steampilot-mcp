"""Offline fixtures only. No external Steam calls or credentials, even in live-mode tests."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from steampilot import branches, project

_PUBLIC_ADAPTER = branches.partner.run


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("Unexpected partner use outside the simulated live provider")

    monkeypatch.setattr(branches.partner, "run", no_network)
    monkeypatch.setattr(branches.partner, "_request", no_network)


def configure(root, sample=True, app_id=123, **other):
    value = {"title": "Example", "app_id": app_id, "sample": sample, **other}
    (root / "steam-pilot.json").write_text(json.dumps(value), encoding="utf-8")
    return project.read(root)


class SteamFixture:
    def __init__(self):
        self.calls = []
        self.versions = [1002, 1001, 1000]
        self.current = 1001
        self.answer = "accepted"
        self.effect = True
        self.read_errors = set()
        self.on_write = None
        self.on_branches = None
        self.payloads = {}

    def __call__(self, root, cfg, action, **opts):
        assert cfg == {"app_id": 123, "sample": False}
        self.calls.append(action)
        if action == "promote":
            assert set(opts) == {"branch", "build_id", "confirm"}
            assert opts["branch"] == "qa" and opts["build_id"] in self.versions
            assert opts["confirm"] == f"PROMOTE 123 {opts['build_id']} qa"
            if self.on_write:
                self.on_write()
            if self.effect:
                self.current = opts["build_id"]
            if self.answer == "timeout":
                raise TimeoutError("raw PRIVATE-TEXT")
            return {
                "app_id": 123,
                "build_id": opts["build_id"],
                "branch": "qa",
                "dry_run": False,
                "status": self.answer,
                "message": "PRIVATE-TEXT",
            }
        assert action in {"branches", "builds", "depots"}
        if action == "builds":
            assert opts == {"count": 100}
        if action == "branches" and self.on_branches:
            self.on_branches()
        if action in self.read_errors:
            raise ValueError("response PRIVATE-TEXT")
        payloads = {
            "branches": {
                "betas": {
                    "qa": {"buildid": str(self.current), "description": "PRIVATE-TEXT"},
                    "public": {"BuildID": 1000, "password": "PRIVATE-TEXT"},
                }
            },
            "builds": {
                "builds": [{"buildID": v, "description": "PRIVATE-TEXT"} for v in self.versions]
            },
            "depots": {
                "depots": {"999902": {"manifests": {"qa": {"gid": "18446744073709551614"}}}}
            },
        }
        return {"app_id": 123, "response": self.payloads.get(action, payloads[action])}


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    provider = SteamFixture()
    monkeypatch.setattr(branches.partner, "run", provider)
    return tmp_path, configure(tmp_path, sample=False), provider


def plan(root, cfg, build_id=1002):
    return branches.run(root, cfg, "plan", branch="qa", build_id=build_id)


def apply(root, cfg, proposal):
    return branches.run(
        root, cfg, "apply", plan_id=proposal["plan_id"], confirm=proposal["confirmation"]
    )


def files(root, section):
    return list((root / ".steampilot" / "branches").glob(f"*/*/{section}/*.json"))


def test_sample_is_persistent_and_rollback_needs_new_confirmation(tmp_path):
    cfg = configure(tmp_path)
    assert branches.run(tmp_path, cfg, "history")["plans"] == []
    status = branches.run(tmp_path, cfg, "status")
    assert status["mode"] == "sample" and status["status"] == "ready"
    assert not (tmp_path / ".steampilot").exists()
    before = plan(tmp_path, cfg)
    assert before["confirmation"].startswith("SAMPLE:123:qa:1002:")
    assert before["from_build_id"] == 1001 and before["to_build_id"] == 1002
    assert before["created_at"].endswith("Z") and before["expires_at"].endswith("Z")
    assert before == branches.run(tmp_path, cfg, "detail", plan_id=before["plan_id"])
    with pytest.raises(ValueError):
        branches.run(tmp_path, cfg, "rollback", plan_id=before["plan_id"])
    assert apply(tmp_path, cfg, before)["status"] == "verified"
    fresh = project.read(tmp_path)
    back = branches.run(tmp_path, fresh, "rollback", plan_id=before["plan_id"])
    assert back["rollback_of"] == before["plan_id"]
    assert back["to_build_id"] == 1001 and back["from_build_id"] == 1002
    assert back["status"] == "planned"
    assert back["confirmation"] != before["confirmation"]
    with pytest.raises(ValueError):
        apply(tmp_path, fresh, {**back, "confirmation": before["confirmation"]})
    check = branches.run(tmp_path, fresh, "status")
    assert {r["branch"]: r["build_id"] for r in check["branches"]} == {"public": 1000, "qa": 1002}
    assert apply(tmp_path, fresh, back)["observed_build_id"] == 1001
    assert len(branches.run(tmp_path, fresh, "history")["plans"]) == 2
    with pytest.raises(ValueError):
        apply(tmp_path, fresh, before)


def test_live_normalizes_without_raw_fields(live):
    root, cfg, api = live
    view = branches.run(root, cfg, "status")
    assert sorted(api.calls) == ["branches", "builds", "depots"]
    assert view["mode"] == "live" and view["status"] == "ready"
    assert view["branches"] == [
        {"branch": "public", "build_id": 1000, "manageable": False},
        {"branch": "qa", "build_id": 1001, "manageable": True},
    ]
    assert view["depots"] == [
        {"depot_id": 999902, "manifest_id": "18446744073709551614", "branch": "qa"}
    ]
    assert view["builds"] == [{"build_id": 1002}, {"build_id": 1001}, {"build_id": 1000}]
    assert "PRIVATE-TEXT" not in json.dumps(view)


@pytest.mark.parametrize(
    "records",
    [
        {"branches": [{"name": "qa"}]},
        {"betas": [{"betaname": "qa", "build_id": 0}]},
        {"items": [{"name": "qa", "BuildID": 1001, "build_id": 1002}]},
        {"betas": {"qa": {"current_build_id": "unknown"}}},
        {"betas": [{"betakey": "qa", "buildid": 1001}, {"betakey": "QA", "buildid": 1001}]},
        {"betas": {"qa": {"name": "production", "build_id": 1001}}},
        {"betas": ["qa"]},
    ],
)
def test_missing_or_ambiguous_is_never_assumed_latest(live, records):
    root, cfg, api = live
    api.payloads["branches"] = records
    view = branches.run(root, cfg, "status")
    assert view["status"] == "partial" and view["branches"][0]["build_id"] is None
    with pytest.raises(ValueError):
        plan(root, cfg)
    assert "promote" not in api.calls


def test_api_identity_and_partial_failure(live):
    root, cfg, api = live
    api.payloads["branches"] = {"appid": 124, "betas": {"qa": {"buildid": 1001}}}
    api.read_errors.add("depots")
    view = branches.run(root, cfg, "status")
    assert view["status"] == "partial" and view["builds"]
    assert view["branches"] == [] and "PRIVATE-TEXT" not in str(view)
    with pytest.raises(ValueError):
        plan(root, cfg)


@pytest.mark.parametrize(
    "branch", ["", "public", "DeFaUlt", "PUBLIC", "qa ", "qa\n", "qa/1", " +quit", "-"]
)
def test_unmanaged_branches_do_not_contact_steam(live, branch):
    root, cfg, api = live
    with pytest.raises(ValueError):
        branches.run(root, cfg, "plan", branch=branch, build_id=1002)
    assert not api.calls


@pytest.mark.parametrize("build", [0, -1, 2**32, "1002", True, 1001, 99999])
def test_bad_or_unchanged_build_is_not_planned(live, build):
    root, cfg, api = live
    with pytest.raises(ValueError):
        plan(root, cfg, build)
    assert "promote" not in api.calls and not files(root, "plans")


def test_live_rechecks_target_and_branch_before_writing(live):
    root, cfg, api = live
    p = plan(root, cfg)
    assert p["confirmation"].startswith("LIVE:123:qa:1002:")
    api.versions.remove(1002)
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    api.versions.append(1002)
    api.current = 1000
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    assert "promote" not in api.calls and not files(root, "attempts")


@pytest.mark.parametrize(
    ("answer", "effect", "expected"),
    [
        ("accepted", True, "verified"),
        ("accepted", False, "mismatch"),
        ("pending_confirmation", False, "pending_confirmation"),
        ("timeout", False, "unknown"),
        ("timeout", True, "verified"),
    ],
)
def test_always_read_back_once_and_never_repeat(live, answer, effect, expected):
    root, cfg, api = live
    api.answer, api.effect = answer, effect
    p = plan(root, cfg)
    api.calls.clear()
    result = apply(root, cfg, p)
    assert api.calls == ["builds", "branches", "promote", "branches"]
    assert result["status"] == expected and result["ok"] is (expected == "verified")
    assert result["confirmation"] is None
    with pytest.raises(ValueError):
        apply(root, project.read(root), p)
    assert api.calls.count("promote") == 1
    assert len(files(root, "attempts")) == 1
    assert "PRIVATE-TEXT" not in str(result) + "".join(f.read_text() for f in root.rglob("*.json"))
    if expected != "verified":
        with pytest.raises(ValueError):
            branches.run(root, cfg, "rollback", plan_id=p["plan_id"])
    api.current = 1002
    assert branches.run(root, cfg, "verify", plan_id=p["plan_id"])["status"] == "verified"
    assert api.calls.count("promote") == 1


def test_readback_failure_does_not_claim_success(live):
    root, cfg, api = live
    p = plan(root, cfg)
    api.on_write = lambda: api.read_errors.add("branches")
    outcome = apply(root, cfg, p)
    assert outcome["status"] == "unknown" and outcome["submission"] == "accepted"
    assert outcome["observed_build_id"] is None


def test_rollback_refuses_to_clobber_new_deploy(live):
    root, cfg, api = live
    p = plan(root, cfg)
    assert apply(root, cfg, p)["status"] == "verified"
    api.current = 1000
    with pytest.raises(ValueError):
        branches.run(root, cfg, "rollback", plan_id=p["plan_id"])
    assert api.calls.count("promote") == 1


def test_stale_config_or_wrong_authorization(live, monkeypatch):
    root, cfg, api = live
    p = plan(root, cfg)
    monkeypatch.setenv("STEAMPILOT_APP_ID", "124")
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    newer = configure(root, sample=False, notes="changed after planning")
    for candidate in (cfg, newer):
        with pytest.raises(ValueError):
            apply(root, candidate, p)
    assert "promote" not in api.calls


def test_manual_change_during_preflight(live):
    root, cfg, api = live
    p = plan(root, cfg)
    api.on_branches = lambda: configure(root, sample=False, notes="late edit")
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    assert "promote" not in api.calls


def test_expiry_checked_after_slow_preflight(live, monkeypatch):
    root, cfg, api = live
    start = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(branches, "_now", lambda: start)
    p = plan(root, cfg)
    api.on_branches = lambda: monkeypatch.setattr(
        branches, "_now", lambda: start + timedelta(minutes=15)
    )
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    detail = branches.run(root, cfg, "detail", plan_id=p["plan_id"])
    assert detail["status"] == "expired" and detail["confirmation"] is None
    assert "promote" not in api.calls


def test_confirmation_and_record_tampering(live):
    root, cfg, api = live
    p = plan(root, cfg)
    with pytest.raises(ValueError):
        apply(root, cfg, {**p, "confirmation": "LIVE:123:qa:1002:BAD"})
    (file,) = files(root, "plans")
    data = json.loads(file.read_text())
    data["to_build_id"] = 1000
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    assert branches.run(root, cfg, "history")["skipped"] == 1
    assert "promote" not in api.calls


def test_cross_mode_replay_is_blocked(live):
    root, cfg, api = live
    real = plan(root, cfg)
    sample = configure(root)
    fake = plan(root, sample)
    api.calls.clear()
    with pytest.raises(ValueError):
        apply(root, sample, real)
    with pytest.raises(ValueError):
        apply(root, cfg, fake)
    assert apply(root, sample, fake)["mode"] == "sample"
    configure(root, sample=False)
    with pytest.raises(ValueError):
        apply(root, cfg, fake)
    assert not api.calls


def test_corrupt_attempt_keeps_plan_consumed(live):
    root, cfg, api = live
    p = plan(root, cfg)
    api.effect = False
    apply(root, cfg, p)
    (record,) = files(root, "attempts")
    record.write_text("invalid body")
    with pytest.raises(ValueError):
        apply(root, cfg, p)
    assert api.calls.count("promote") == 1


def test_concurrent_apply_cannot_submit_twice(live):
    root, cfg, api = live
    p = plan(root, cfg)
    started, release = Event(), Event()

    def pause():
        started.set()
        assert release.wait(5)

    api.on_write = pause
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(apply, root, cfg, p)
        try:
            assert started.wait(5)
            assert len(files(root, "attempts")) == 1
            with pytest.raises(ValueError):
                apply(root, cfg, p)
        finally:
            release.set()
        assert first.result()["status"] == "verified"
    assert api.calls.count("promote") == 1


def test_pending_result_invalidates_parallel_plans(live):
    root, cfg, api = live
    p1, p2 = plan(root, cfg), plan(root, cfg)
    assert p1["plan_id"] != p2["plan_id"]
    api.answer = "pending_confirmation"
    api.effect = False
    assert apply(root, cfg, p1)["status"] == "pending_confirmation"
    with pytest.raises(ValueError):
        apply(root, cfg, p2)
    assert api.calls.count("promote") == 1


def test_plan_cannot_escape_project_or_switch_app(live, monkeypatch):
    root, cfg, api = live
    p = plan(root, cfg)
    for bad in ("../settings", "/absolute.json", "l-../state.json", p["plan_id"] + ".json"):
        with pytest.raises(ValueError):
            branches.run(root, cfg, "detail", plan_id=bad)
    monkeypatch.setenv("STEAMPILOT_APP_ID", "124")
    new = configure(root, sample=False, app_id=124)
    with pytest.raises(ValueError):
        apply(root, new, p)
    assert "promote" not in api.calls


@pytest.mark.parametrize("app_id", [0, 480])
def test_disallow_invalid_live_id(live, monkeypatch, app_id):
    root, _, api = live
    monkeypatch.setenv("STEAMPILOT_APP_ID", str(app_id))
    cfg = configure(root, sample=False, app_id=app_id)
    with pytest.raises(ValueError):
        branches.run(root, cfg, "status")
    assert not api.calls


def test_adapter_routes_only_to_v2_named_branch(live, monkeypatch):
    root, cfg, _ = live
    requests = []
    current = 1001

    def private_mock(url, fields, *, write=False):
        nonlocal current
        requests.append((url, write))
        assert url.startswith("https://partner.steam-api.com/ISteamApps/")
        assert fields["appid"] == 123
        if write:
            assert url.endswith("/SetAppBuildLive/v2/")
            assert fields == {"appid": 123, "buildid": 1002, "betakey": "qa"}
            current = fields["buildid"]
            return 200, {"response": {"result": 1}}
        if url.endswith("/GetAppBuilds/v1/"):
            return 200, {"response": {"builds": {"1001": {}, "1002": {}}}}
        assert url.endswith("/GetAppBetas/v1/")
        return 200, {"response": {"betas": [{"BetaName": "qa", "BuildID": str(current)}]}}

    # Patch the HTTP boundary before restoring the adapter. No credential reads.
    monkeypatch.setattr(branches.partner, "_request", private_mock)
    monkeypatch.setattr(branches.partner, "run", _PUBLIC_ADAPTER)
    result = apply(root, cfg, plan(root, cfg))
    assert result["submission"] == "accepted" and result["status"] == "verified"
    assert [write for _, write in requests] == [False, False, False, False, True, False]
