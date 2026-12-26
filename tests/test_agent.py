"""Local assistant plans in disposable fixtures. No game code, accounts or live services."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from steampilot import agent, copydesk, pipe, project
from steampilot.agent import Agent, Media, Packaging, Product
from steampilot.common import CONFIG, atomic, pretty
from steampilot.service import Workspace


@pytest.fixture
def demo(tmp_path):
    src = Path(__file__).resolve().parents[1] / "examples" / "demo"
    return shutil.copytree(
        src, tmp_path / "练习副本", ignore=shutil.ignore_patterns(".steampilot")
    ).resolve()


@pytest.fixture
def game(tmp_path):
    root = tmp_path.resolve()
    cfg = project.validate(
        {
            "title": "Test game",
            "app_id": 123456,
            "game_languages": ["english"],
            "release_date": "2027-04-15",
            "confirmed": ["page", "media", "install", "launch", "price", "package"],
            "store": {
                "primary": "english",
                "languages": ["english", "schinese"],
                "texts": {"english": {"short": "A note for {name}.", "long": "Sail away."}},
                "tags": ["Puzzle"],
                "features": ["Letters"],
            },
        }
    )
    atomic(root / CONFIG, pretty(cfg))
    return Agent(Workspace(root))


def test_uninitialized_preview_is_pure_and_commit_is_exclusive(tmp_path):
    agent1 = Agent(Workspace(tmp_path))
    initial = agent1.begin()
    assert initial["state"] == "uninitialized" and initial["revision"] is None
    plan = agent1.prepare(
        Product(title="Project", primary="english", add_languages=["schinese"]), False, None
    )
    assert plan["status"] == "preview" and not list(tmp_path.iterdir())
    agent2 = Agent(Workspace(tmp_path))
    other = agent2.prepare(Product(title="Concurrent"), False, None)
    first = agent1.commit(plan["plan_id"])
    assert (
        first["created"] and first["status"] == "saved_local" and first["external_effect"] == "none"
    )
    saved = project.read(tmp_path)
    assert saved["store"]["languages"] == ["english", "schinese"]
    assert saved["store"]["primary"] == "english"
    assert saved["title"] == "Project" and saved["app_id"] == 0
    assert project.revision(saved) == first["revision"]
    assert agent1.begin()["state"] == "configured"
    with pytest.raises(ValueError):
        agent1.commit(plan["plan_id"])
    with pytest.raises(ValueError):
        agent2.commit(other["plan_id"])
    assert project.read(tmp_path) == saved
    assert not list((tmp_path / ".steampilot").glob("init-*.tmp"))


def test_prepare_existing_needs_revision_and_preserves_unrelated_evidence(game):
    current = game.begin()
    with pytest.raises(ValueError):
        game.prepare(None, False, None)
    original = project.read(game.root)
    unchanged = game.prepare(None, False, current["revision"])
    assert unchanged["status"] == "unchanged" and game.pending() == []
    plan = game.prepare(Product(tags=["Adventure"]), False, current["revision"])
    assert project.read(game.root) == original
    assert "page" in plan["cleared_confirmations"]
    assert "price" not in plan["cleared_confirmations"]
    game.commit(plan["plan_id"])
    result = project.read(game.root)
    assert result["store"]["tags"] == ["Adventure"]
    assert result["store"]["features"] == original["store"]["features"]
    assert result["store"]["texts"] == original["store"]["texts"]
    assert "page" not in result["confirmed"] and "price" in result["confirmed"]


def test_configure_product_depot_and_media_as_one_change(game):
    (game.root / "images").mkdir()
    (game.root / "images" / "a.png").write_bytes(b"placeholder for a path check only")
    original = project.read(game.root)
    plan = game.configure(
        project.revision(original),
        product=Product(platforms=["windows", "linux"], release_date="", features=["Flights"]),
        packaging=Packaging(
            branch="qa",
            depots=[project.Depot(id=456, platform="windows", root="release", launch="game.exe")],
        ),
        media=Media(assets={"header": "images/a.png"}, screenshots=["images/a.png"]),
    )
    assert set(plan["cleared_confirmations"]) == set(original["confirmed"])
    assert project.read(game.root) == original
    game.commit(plan["plan_id"])
    saved = project.read(game.root)
    assert saved["build"]["branch"] == "qa" and saved["build"]["depots"][0]["id"] == 456
    assert saved["store"]["assets"] == {"header": "images/a.png"}
    assert saved["game_languages"] == original["game_languages"]
    assert saved["release_date"] == "" and saved["confirmed"] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"media": Media(assets={"nonexistent": "test.png"})},
        {"media": Media(trailers=["../outside.mp4"])},
        {"media": Media(screenshots=["missing.png"])},
        {"packaging": Packaging(branch="PUBLIC")},
        {"packaging": Packaging(branch="default")},
        {"packaging": Packaging(source_vdf="../bad.vdf")},
        {"product": Product(primary="unknown")},
    ],
)
def test_reject_invalid_partial_update_without_staging(game, changes):
    original = project.read(game.root)
    with pytest.raises(ValueError):
        game.configure(project.revision(original), **changes)
    assert game.pending() == []
    assert project.read(game.root) == original


def test_strict_product_scope_and_identity_guards(game):
    with pytest.raises(ValidationError):
        Product(app_id="999")
    with pytest.raises(ValidationError):
        Product(confirmed=["launch"])
    before = project.read(game.root)
    with pytest.raises(ValueError):
        game.stage(before, {**before, "sample": True}, "bad")
    bound = Agent(game.space, store_link=True)
    with pytest.raises(ValueError):
        bound.configure(project.revision(before), product=Product(app_id=8765))
    assert not bound.pending() and not game.pending()


def test_expired_discarded_evicted_and_other_session_plans_do_not_write(game, monkeypatch):
    now = 100
    monkeypatch.setattr(agent, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(agent, "LIMIT_PLANS", 2)
    old = project.read(game.root)
    pids = [
        game.configure(project.revision(old), product=Product(title=f"Draft {i}"))["plan_id"]
        for i in range(3)
    ]
    with pytest.raises(ValueError):
        game.commit(pids[0])
    with pytest.raises(ValueError):
        Agent(game.space).commit(pids[1])
    assert game.discard(pids[1])["status"] == "discarded"
    with pytest.raises(ValueError):
        game.commit(pids[1])
    assert game.pending()[0]["plan_id"] == pids[2]
    now += agent.MAX_AGE
    with pytest.raises(ValueError):
        game.details(pids[2])
    with pytest.raises(ValueError):
        game.commit(pids[2])
    assert game.pending() == [] and project.read(game.root) == old


def test_plan_pages_in_sequence_and_invalid_offsets(game, monkeypatch):
    monkeypatch.setattr(agent, "MAX_DIFF", 18)
    plan = game.configure(game.begin()["revision"], product=Product(title="New title"))
    pid = plan["plan_id"]
    assert plan["next_offset"] == 18 and game.details(pid)["diff"] == plan["diff"]
    combined = plan["diff"]
    cursor = plan["next_offset"]
    while cursor is not None:
        part = game.details(pid, cursor)
        assert part["offset"] == len(combined)
        combined += part["diff"]
        cursor = part["next_offset"]
    assert "Test game" in combined and "New title" in combined
    for offset in (-1, len(combined)):
        with pytest.raises(ValueError):
            game.details(pid, offset)


def test_concurrent_config_writes_and_snapshot_restore(game):
    before = project.read(game.root)
    base = project.revision(before)
    first = game.configure(base, product=Product(title="First edit"))
    stale = game.configure(base, product=Product(title="Stale edit"))
    saved = game.commit(first["plan_id"])
    with pytest.raises(ValueError):
        game.commit(stale["plan_id"])
    with pytest.raises(ValueError):
        game.configure(base, product=Product(title="Still stale"))
    snapshot = Path(saved["backup"]).name
    preview = game.restore(saved["revision"], snapshot)
    assert preview["intent"] == "restore" and "Test game" in preview["diff"]
    assert project.read(game.root)["title"] == "First edit"
    with pytest.raises(ValueError):
        game.restore(saved["revision"], "../outside.json")
    game.commit(preview["plan_id"])
    restored = project.read(game.root)
    assert restored["title"] == "Test game" and restored["store"] == before["store"]
    assert "page" not in restored["confirmed"]
    assert len(project.history(game.root)) == 2


def test_readonly_can_preview_new_and_existing_projects_but_never_commit(game, tmp_path):
    untouched = tmp_path / "empty"
    untouched.mkdir()
    for root in (game.root, untouched):
        readonly = Agent(Workspace(root, readonly=True))
        before = set(root.iterdir())
        initial = readonly.begin()
        assert not initial["capabilities"]["local_writes"]
        plan = readonly.prepare(Product(title="Preview"), False, initial["revision"])
        assert plan["next"] == "readonly"
        with pytest.raises(ValueError):
            readonly.commit(plan["plan_id"])
        assert set(root.iterdir()) == before


def test_demo_remediation_excludes_only_flagged_file_and_preserves_sources(demo):
    session = Agent(Workspace(demo))
    before = session.begin()
    assert before["state"] == "sample" and before["external_state"] == "not_checked"
    assert "pilot_fix_packaging" in before["next"]
    page = agent.findings(demo, project.read(demo), area="pipe", level="error", limit=1)
    assert page["issues"][0]["code"] == "pipe.demo_forbidden"
    assert page["issues"][0]["suggested_tool"] == "pilot_fix_packaging"
    plan = session.fix_packaging(before["revision"])
    assert plan["excluded"] == ["payload/windows/Full/storm.txt"]
    assert plan["files_removed"] == 0 and plan["remaining_errors"] == 0
    payload = demo / "payload" / "windows" / "Full" / "storm.txt"
    contents = payload.read_bytes()
    assert project.read(demo)["build"]["depots"][0]["exclude"] == []
    session.commit(plan["plan_id"])
    cfg = project.read(demo)
    assert cfg["build"]["depots"][0]["exclude"] == ["Full/storm.txt"]
    assert cfg["build"]["demo_forbidden"] == ["Full/*"]
    assert payload.read_bytes() == contents and not any(
        row["level"] == "error" for row in pipe.audit(demo, cfg)
    )
    assert session.fix_packaging(project.revision(cfg))["status"] == "unchanged"


def test_fix_packaging_never_broadens_slashless_rule_to_nested_files(demo):
    session = Agent(Workspace(demo))
    (demo / "payload" / "windows" / "debug.log").write_text("fixture", encoding="utf8")
    proposal = session.fix_packaging(session.begin()["revision"], include_debug=True)
    assert "payload/windows/debug.log" not in proposal["excluded"]
    assert "payload/windows/debug.log" in proposal["skipped"]


def test_translation_approval_uses_same_revision_and_source_invalidation(game):
    initial = project.read(game.root)
    row = copydesk.tasks(initial, "schinese")["tasks"][0]
    edit = copydesk.Edit(
        key=row["key"],
        language=row["language"],
        text="给 {name} 的信。",
        source_sha256=row["source_sha256"],
        target_sha256=row["target_sha256"],
        reviewed=True,
    )
    changes = copydesk.Changes(base=project.revision(initial), edits=[edit])
    preview = game.edit_copy(changes)
    assert preview["intent"] == "edit_copy"
    assert project.read(game.root) == initial
    saved = game.commit(preview["plan_id"])
    assert copydesk.tasks(project.read(game.root))["counts"]["current"] == 1
    with pytest.raises(ValueError):
        game.edit_copy(changes)
    update = copydesk.Changes(
        base=saved["revision"],
        edits=[copydesk.Edit(language="english", key="short", text="A new note for {name}.")],
    )
    game.commit(game.edit_copy(update)["plan_id"])
    assert copydesk.tasks(project.read(game.root))["counts"]["stale"] == 1
    switched = game.configure(game.begin()["revision"], product=Product(primary="schinese"))
    game.commit(switched["plan_id"])
    assert not project.read(game.root)["store"]["translation_hashes"]


def test_restoring_another_app_cannot_resurrect_its_old_confirmations(game):
    original = project.read(game.root)
    assert original["confirmed"]
    switched = game.configure(project.revision(original), product=Product(app_id=654321))
    saved = game.commit(switched["plan_id"])
    assert not project.read(game.root)["confirmed"]
    restore = game.restore(saved["revision"], Path(saved["backup"]).name)
    game.commit(restore["plan_id"])
    result = project.read(game.root)
    assert result["app_id"] == original["app_id"]
    assert result["confirmed"] == []


def test_same_app_restore_never_adds_signoffs_removed_since_snapshot(game):
    original = project.read(game.root)
    current = {
        **original,
        "notes": "A later review invalidated the other checks.",
        "confirmed": ["price"],
    }
    saved = project.save(game.root, current, project.revision(original))
    proposal = game.restore(saved["revision"], Path(saved["backup"]).name)
    assert project.read(game.root) == current
    game.commit(proposal["plan_id"])
    restored = project.read(game.root)
    assert restored["app_id"] == original["app_id"]
    assert restored["notes"] == original["notes"]
    assert set(restored["confirmed"]) <= set(current["confirmed"])
