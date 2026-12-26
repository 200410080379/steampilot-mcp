"""Exercise pure copy functions with synthetic projects only."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from steampilot import copydesk, project, store
from steampilot.copydesk import Changes, apply, tasks


@pytest.fixture
def cfg():
    return project.validate(
        {
            "title": "渡口",
            "sample": True,
            "app_id": 123456,
            "kind": "demo",
            "notes": "Private release note",
            "game_languages": ["schinese"],
            "build": {"branch": "qa"},
            "store": {
                "primary": "schinese",
                "languages": ["schinese", "english", "japanese"],
                "texts": {
                    "schinese": {
                        "short": "把信交给 {player}。",
                        "long": "[b]出发[/b]，航程 %d 公里。",
                    },
                    "english": {"short": "Deliver to {player}."},
                },
                "achievements": [
                    {
                        "id": "FIRST",
                        "texts": {
                            "schinese": {"name": "第一封信", "description": "投递 %s1 封信。"},
                            "english": {"name": "First letter"},
                        },
                    }
                ],
            },
        }
    )


def batch(cfg, *edits, **extra):
    return Changes(base=project.revision(cfg), edits=list(edits), **extra)


def draft(text, language="schinese", key="short", **extra):
    return {"language": language, "key": key, "text": text, **extra}


def translation(row, text=None):
    edit = {k: row[k] for k in ("language", "key", "source_sha256", "target_sha256")}
    edit.update(reviewed=True, text=text if text is not None else row["target"])
    return edit


def _complete(cfg):
    ready = tasks(cfg)["tasks"]
    return apply(
        cfg, batch(cfg, *(translation(row, row["target"] or row["source"]) for row in ready))
    )


def test_first_use_does_not_require_external_files_or_english():
    cfg = project.validate({"title": "Local project"})
    result = apply(cfg, batch(cfg, draft("投递信件。"), add_languages=["english"]))
    page = tasks(result)
    assert page["counts"]["blocked"] == 1
    assert page["missing_sources"] == ["long"]
    assert page["tasks"][0]["source"] == "投递信件。"
    assert result["game_languages"] == ["schinese"]
    assert cfg["store"]["texts"]["schinese"]["short"] == ""


def test_strict_schema_can_be_exposed_to_mcp_and_roundtrip(cfg):
    schema = Changes.model_json_schema()
    assert schema["additionalProperties"] is False and schema["required"] == ["base"]
    assert schema["$defs"]["Edit"]["additionalProperties"] is False
    assert schema["$defs"]["Achievement"]["additionalProperties"] is False
    changes = batch(cfg, draft("改给 {player}。"))
    assert Changes.model_validate_json(changes.model_dump_json()) == changes


def test_partial_edits_and_creation_leave_original_and_other_fields_intact(cfg):
    original = deepcopy(cfg)
    result = apply(
        cfg,
        batch(
            cfg,
            draft("新航线，寻找 {player}。"),
            draft("First delivery", "english", "achievement.FIRST.name"),
            add_languages=["french"],
            achievements=[{"id": "ISLAND", "name": "小岛", "description": "到达第一座小岛。"}],
        ),
    )
    assert cfg == original
    expected = deepcopy(original)
    page = expected["store"]
    page["languages"].append("french")
    page["texts"]["schinese"]["short"] = "新航线，寻找 {player}。"
    page["achievements"][0]["texts"]["english"]["name"] = "First delivery"
    page["achievements"].append(
        {
            "id": "ISLAND",
            "texts": {
                "schinese": {
                    "name": "小岛",
                    "description": "到达第一座小岛。",
                }
            },
        }
    )
    assert result == expected
    result["store"]["features"].append("island")
    assert cfg == original


def test_pagination_language_and_untracked_filter(cfg):
    result = tasks(cfg, limit=3)
    assert result["revision"] == project.revision(cfg)
    assert result["counts"] == {
        "missing": 6,
        "untracked": 2,
        "current": 0,
        "stale": 0,
        "blocked": 0,
    }
    assert result["total"] == 8 and result["next_offset"] == 3
    rows = []
    while True:
        rows += result["tasks"]
        if result["next_offset"] is None:
            break
        result = tasks(cfg, offset=result["next_offset"], limit=3)
    assert rows == tasks(cfg)["tasks"]
    assert len({(r["key"], r["language"]) for r in rows}) == 8
    assert rows[0]["placeholders"] == ["{player}"]
    assert "Private release note" not in json.dumps(rows)
    assert rows[0]["target_sha256"] == hashlib.sha256(b"Deliver to {player}.").hexdigest()
    assert rows[1]["target_sha256"] == hashlib.sha256(b"").hexdigest()
    assert tasks(cfg, language="english", include_untracked=False)["total"] == 2
    assert tasks(cfg, offset=999)["next_offset"] is None and tasks(cfg, offset=999)["tasks"] == []


def test_queue_never_splits_an_individual_row(cfg, monkeypatch):
    monkeypatch.setattr(copydesk, "_PAGE_BUDGET", 1)
    first = tasks(cfg)
    assert first["next_offset"] == 1
    assert first["tasks"][0]["source"] == cfg["store"]["texts"]["schinese"]["short"]
    assert tasks(cfg, offset=1)["tasks"][0]["language"] == "japanese"


def test_review_hashes_match_legacy_store_and_stale_only_changed_sources(cfg):
    complete = _complete(cfg)
    assert tasks(complete)["counts"]["current"] == 8
    assert not tasks(complete)["tasks"]
    assert not store.run(None, complete, "translations")["tasks"]
    result = apply(
        complete,
        batch(
            complete,
            draft("收件人是 {player}。"),
            draft("新成就名", "schinese", "achievement.FIRST.name"),
        ),
    )
    page = tasks(result, include_untracked=False)
    assert page["counts"]["stale"] == 4 and page["counts"]["current"] == 4
    assert {r["key"] for r in page["tasks"]} == {"short", "achievement.FIRST.name"}
    assert all(r["status"] == "stale" for r in page["tasks"])
    assert store.run(None, result, "translations")["total"] == 4
    original = cfg["store"]["texts"]["schinese"]["short"]
    restored = apply(result, batch(result, draft(original)))
    assert tasks(restored)["counts"]["stale"] == 2
    assert tasks(restored)["counts"]["current"] == 6


def test_unreviewed_changes_remove_only_one_prior_hash(cfg):
    current = _complete(cfg)
    result = apply(current, batch(current, draft("Talk to {player}.", "english")))
    assert tasks(result)["counts"]["untracked"] == 1
    assert tasks(result)["counts"]["current"] == 7
    assert "short" not in result["store"]["translation_hashes"]["english"]
    assert "short" in current["store"]["translation_hashes"]["english"]
    row = tasks(result)["tasks"][0]
    verified = apply(result, batch(result, translation(row)))
    assert tasks(verified)["total"] == 0
    assert verified["store"]["texts"] == result["store"]["texts"]


def test_clear_is_explicit_and_does_not_cascade(cfg):
    complete = _complete(cfg)
    result = apply(
        complete, batch(complete, {"language": "english", "key": "short", "clear": True})
    )
    assert tasks(result)["tasks"][0]["status"] == "missing"
    assert result["store"]["texts"]["english"]["short"] == ""
    assert "short" not in result["store"]["translation_hashes"]["english"]
    cleared = apply(
        complete, batch(complete, {"language": "schinese", "key": "short", "clear": True})
    )
    assert tasks(cleared)["counts"]["blocked"] == 2
    assert cleared["store"]["texts"]["english"] == complete["store"]["texts"]["english"]
    with pytest.raises(ValueError, match="源文"):
        apply(cleared, batch(cleared, draft("Orphan", "english")))


@pytest.mark.parametrize(
    "options",
    [
        {"offset": -1},
        {"offset": True},
        {"limit": 0},
        {"limit": 101},
        {"limit": "2"},
        {"language": "schinese"},
        {"language": "french"},
        {"include_untracked": 1},
    ],
)
def test_queue_rejects_invalid_options(cfg, options):
    with pytest.raises(ValueError):
        tasks(cfg, **options)


@pytest.mark.parametrize(
    "bad",
    [
        {"app_id": 1},
        {"edits": []},
        {"add_languages": ["english", "english"]},
        {"edits": [draft("")]},
        {"edits": [draft("  \n\u200b")]},
        {"edits": [draft("x\0")]},
        {"edits": [draft("😀" * 50001)]},
        {"edits": [draft("X", clear=True)]},
        {"edits": [draft("X", reviewed=True)]},
        {"edits": [draft("X", reviewed=1)]},
        {"edits": [draft("X", clear="false")]},
        {"edits": [draft("X", extra=True)]},
        {"edits": [draft("X", key="achievement.a.b.name")]},
        {"edits": [draft("X", key="build.branch")]},
        {"edits": [draft("X", language="../fr")]},
        {"edits": [draft("X"), draft("Y")]},
        {"edits": [{"language": "english", "key": "short"}]},
        {"achievements": [{"id": "FIRST", "name": "OK", "description": " "}]},
        {"achievements": [{"id": id_, "name": "OK", "description": "OK"} for id_ in ["A", "a"]]},
    ],
)
def test_invalid_or_ambiguous_batch_is_rejected(cfg, bad):
    with pytest.raises(ValidationError):
        Changes(base=project.revision(cfg), **bad)


@pytest.mark.parametrize("field", ["source_sha256", "target_sha256"])
def test_conflicts_do_not_partially_apply_or_consume_tasks(cfg, field):
    before = deepcopy(cfg)
    row = translation(tasks(cfg)["tasks"][0])
    row[field] = "0" * 64
    changes = batch(
        cfg, draft("更名", "schinese", "achievement.FIRST.name"), row, add_languages=["french"]
    )
    with pytest.raises(ValueError, match="变更"):
        apply(cfg, changes)
    assert cfg == before
    with pytest.raises(ValueError, match="版本"):
        apply({**cfg, "title": "Renamed"}, changes)


def test_no_implicit_overwrites_or_same_batch_source_approval(cfg):
    new = {"id": "FIRST", "name": "X", "description": "Y"}
    for changes in [
        batch(cfg, achievements=[new]),
        batch(cfg, achievements=[{**new, "id": "first"}]),
        batch(cfg, add_languages=["schinese"]),
        batch(cfg, add_languages=["nonexistent"]),
        batch(cfg, draft("X", key="achievement.first.name")),
        batch(cfg, draft("X", key="achievement.Z.name"), achievements=[{**new, "id": "Z"}]),
        batch(cfg, draft("X", "english", allow_placeholder_change=True)),
        batch(cfg, draft("X", "french")),
    ]:
        with pytest.raises(ValueError):
            apply(cfg, changes)
    row = translation(tasks(cfg)["tasks"][0])
    for edits in [[row, draft("查找 {player}")], [draft("查找 {player}"), row]]:
        with pytest.raises(ValueError):
            apply(cfg, batch(cfg, *edits))


@pytest.mark.parametrize(
    ("src", "target"),
    [
        ("{name} {name}", "{name}"),
        ("{{player}}", "{player}"),
        ("${price}", "{price}"),
        ("Balance %d / %s", "%s / %d"),
        ("%s1 %s2", "%s2 %s2"),
        ("[b]Text[/b]", "[i]Translated[/i]"),
        ("{count:02d}", "{count}"),
        ("A {0}", "B {0} {1}"),
        ("%0.2f", "%d"),
    ],
)
def test_placeholders_are_required_even_for_plain_draft_edits(cfg, src, target):
    cfg["store"]["texts"]["schinese"]["short"] = src
    with pytest.raises(ValueError, match="占位符"):
        apply(cfg, batch(cfg, draft(target, "english")))


def test_named_placeholders_can_move_and_source_changes_must_be_explicit(cfg):
    source = "{name} {{count}} ${value} %1$s %2$d"
    with pytest.raises(ValueError):
        apply(cfg, batch(cfg, draft(source)))
    result = apply(cfg, batch(cfg, draft(source, allow_placeholder_change=True)))
    assert tasks(result)["tasks"][0]["source"] == source
    translated = "%2$d %1$s ${value} {{count}} {name}"
    merged = apply(result, batch(result, draft(translated, "english")))
    assert merged["store"]["texts"]["english"]["short"] == translated


def test_legacy_digest_cannot_hide_placeholder_loss(cfg):
    result = _complete(cfg)
    result["store"]["texts"]["english"]["short"] = "No variable"
    page = tasks(result, include_untracked=False)
    assert page["total"] == page["counts"]["invalid"] == 1
    assert page["tasks"][0]["status"] == "invalid"
    fixed = apply(result, batch(result, translation(page["tasks"][0], "Deliver to {player}.")))
    assert tasks(fixed)["total"] == 0


def test_steam_image_reference_and_adjacent_slots_keep_exact_values(cfg):
    row = cfg["store"]["texts"]["schinese"]
    row["short"] = "[img]{STEAM_APP_IMAGE}/post.gif[/img] %d%s"
    task = tasks(cfg)["tasks"][0]
    assert task["placeholders"] == ["[img]{STEAM_APP_IMAGE}/post.gif[/img]", "%d", "%s"]
    for altered in [
        row["short"].replace("post.gif", "other.gif"),
        row["short"].replace("%d%s", "%s%d"),
    ]:
        with pytest.raises(ValueError, match="占位符"):
            apply(cfg, batch(cfg, draft(altered, "english")))
