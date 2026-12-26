"""Handoff checks with local projects and strictly simulated remote reads."""

import json

import pytest

from steampilot import brief, partner, project, release
from steampilot.service import Workspace


@pytest.fixture(autouse=True)
def no_steam(monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("Do not contact Steam or read any account in these tests")

    monkeypatch.setattr(partner, "run", forbid)
    monkeypatch.setattr(partner, "_request", forbid)


@pytest.fixture
def root(tmp_path):
    (tmp_path / "payload").mkdir()
    (tmp_path / "payload/Game.exe").write_bytes(b"test")
    data = {
        "title": "Playtest",
        "app_id": 123,
        "kind": "game",
        "confirmed": ["survey", "page"],
        "build": {
            "branch": "qa",
            "depots": [{"id": 321, "platform": "windows", "root": "payload", "launch": "Game.exe"}],
            "store_depots": [321],
            "dev_depots": [321],
        },
    }
    (tmp_path / "steam-pilot.json").write_text(json.dumps(data))
    return tmp_path


def change(root, **updates):
    (root / "steam-pilot.json").write_text(json.dumps({**project.read(root), **updates}))


class FakeWorkspace:
    def __init__(self, root):
        self.root = root
        self.local = Workspace(root, readonly=True)
        self.online = True
        self.partner_read = True
        self.events = []
        self.page = {
            "app_id": 123,
            "public_app_id": 123,
            "language": "schinese",
            "status": "different",
            "mode": "store_page",
            "url": "https://store.steampowered.com/app/123/",
            "differences": [{"field": "title", "actual": "UNTRUSTED TEXT"}],
            "possible_fallback": [],
            "unknown": [],
            "unfilled": [],
        }
        self.state = {
            "app_id": 123,
            "mode": "live",
            "status": "ready",
            "branches": [{"branch": "qa", "build_id": 42}, {"branch": "public", "build_id": 1}],
            "depots": [{"depot_id": 321, "branch": "qa", "manifest_id": "5555"}],
        }
        self.on_page = None
        self.clean = False

    def run(self, action, **opts):
        self.events.append(action)
        if action == "market.verify":
            assert opts == {"country": "US", "language": "schinese"}
            if self.on_page:
                self.on_page()
            return self.page
        if action == "branches.status":
            assert not opts
            return self.state
        assert action in {"check", "pipe.vdf"}
        result = self.local.run(action, **opts)
        if self.clean and action == "check":
            result["issues"] = []
            result["counts"] = {level: 0 for level in result["counts"]}
            result["checklist"] = [{**row, "done": True} for row in result["checklist"]]
            result["ok"] = True
        return result


def test_default_is_offline_even_with_permissions_and_does_not_write(root):
    space = FakeWorkspace(root)
    result = brief.run(space)
    assert result["mode"] == "project" and result["grade"] == "blocked"
    assert result["build"]["file_count"] == 1 and result["build"]["bytes"] == 4
    assert len(result["build"]["digest"]) == 64
    assert result["store"]["counts"]["error"] > 0 and result["next_actions"][0]["level"] == "error"
    assert result["public"]["status"] == result["publisher"]["status"] == "not_requested"
    assert set(space.events) == {"check", "pipe.vdf"}
    assert result["manual"]["recorded"] == ["survey", "page"] and result["unverified"]
    assert not (root / ".steampilot").exists()


def test_empty_config_defaults_and_no_optimistic_release_claim(root):
    change(root, build={}, app_id=0)
    item = brief.run(Workspace(root, readonly=True))
    assert item["grade"] == "blocked" and not item["build"]["inventory_ok"]
    assert item["build"]["digest"] is None
    assert not (root / ".steampilot").exists()


def test_not_authorized_is_explicit(root):
    space = FakeWorkspace(root)
    space.online = space.partner_read = False
    result = brief.run(space, public=True, publisher=True, expected_build_id=42)
    assert result["public"]["status"] == result["publisher"]["status"] == "not_authorized"
    assert result["publisher"]["branch_status"] == "not_checked"
    assert set(space.events) == {"check", "pipe.vdf"}


def test_sample_branch_readback_is_only_sandbox(root):
    change(root, sample=True)
    result = brief.run(
        Workspace(root, readonly=True, online=True),
        public=True,
        publisher=True,
        expected_build_id=1001,
    )
    assert result["publisher"]["mode"] == "sample" and result["mode"] == "sample"
    assert result["public"]["status"] == "sample_offline"
    assert result["publisher"]["branch_status"] == "match"
    assert result["publisher"]["observed_build_id"] == 1001
    assert not (root / ".steampilot").exists()


def test_valid_local_evidence_is_not_a_release(root):
    space = FakeWorkspace(root)
    space.clean = True
    result = brief.run(space)
    assert result["grade"] == "local_checks_clear"
    assert result["unverified"] and "实际开售" in str(result["unverified"])
    assert result["next_actions"] and result["manual"]["pending"] == []
    assert len(result["manual"]["recorded"]) == len(release.checklist(project.read(root)))


@pytest.mark.parametrize(
    ("observed", "expected", "grade", "comparison"),
    [
        (42, 42, "local_checks_clear", "match"),
        (42, None, "local_checks_clear", "observed"),
        (99, 42, "blocked", "mismatch"),
        (None, 42, "needs_review", "unknown"),
    ],
)
def test_build_comparison_never_infers_missing_id(root, observed, expected, grade, comparison):
    space = FakeWorkspace(root)
    space.clean = True
    space.state["branches"][0]["build_id"] = observed
    result = brief.run(space, publisher=True, branch="qa", expected_build_id=expected)
    assert result["grade"] == grade
    assert result["publisher"]["branch_status"] == comparison
    assert result["publisher"]["observed_build_id"] == observed
    assert len([e for e in space.events if e == "branches.status"]) == 1


def test_public_difference_is_field_only_and_depots_belong_to_specific_branch(root):
    space = FakeWorkspace(root)
    space.clean = True
    report = brief.run(space, publisher=True, public=True, branch="public", expected_build_id=1)
    assert report["grade"] == "needs_review" and report["public"]["differences"] == ["title"]
    assert "UNTRUSTED TEXT" not in str(report)
    assert report["publisher"]["branch_status"] == "match"
    assert report["publisher"]["missing_from_response"] == []
    assert report["publisher"]["without_branch_manifest"] == [321]
    space.state["depots"] = [{"depot_id": 333, "branch": "qa", "manifest_id": "abc"}]
    report = brief.run(space, publisher=True)
    assert report["publisher"]["missing_from_response"] == [321]
    assert report["grade"] == "needs_review"


def test_empty_inventory_cannot_disprove_ownership(root):
    space = FakeWorkspace(root)
    space.state.update(status="partial", depots=[])
    result = brief.run(space, publisher=True)
    assert result["publisher"]["missing_from_response"] is None
    assert result["publisher"]["without_branch_manifest"] == [321]


@pytest.mark.parametrize("key", ["public_app_id", "app_id", "mode"])
def test_foreign_response_rejected(root, key):
    space = FakeWorkspace(root)
    if key == "mode":
        space.state["mode"] = "sample"
    else:
        space.page[key] = 999
    with pytest.raises(ValueError):
        brief.run(space, public=True, publisher=True)


@pytest.mark.parametrize("target", ["config", "media", "build"])
def test_detect_mutation_during_public_read(root, target):
    space = FakeWorkspace(root)
    image = root / "shot.png"
    image.write_bytes(b"bad image")
    change(root, store={"screenshots": ["shot.png"]})

    def mutate():
        if target == "config":
            change(root, title="new")
        elif target == "media":
            image.write_bytes(b"two")
        else:
            (root / "payload/Game.exe").write_bytes(b"next")

    space.on_page = mutate
    with pytest.raises(ValueError, match="混合"):
        brief.run(space, public=True, publisher=True)
    if target != "build":
        assert "branches.status" not in space.events


def test_unknown_remote_error_contains_no_original_text(root):
    space = FakeWorkspace(root)

    def broken():
        raise ValueError("PRIVATE TEXT")

    space.on_page = broken
    result = brief.run(space, public=True)
    assert result["public"]["status"] == "unavailable"
    assert "PRIVATE TEXT" not in str(result)


@pytest.mark.parametrize(
    "opts",
    [
        {"publisher": "false"},
        {"public": 1},
        {"expected_build_id": 2},
        {"publisher": True, "expected_build_id": True},
        {"branch": "../qa"},
        {"language": "all"},
    ],
)
def test_bad_options_do_not_query(root, opts):
    space = FakeWorkspace(root)
    with pytest.raises(ValueError):
        brief.run(space, **opts)
    assert not space.events
