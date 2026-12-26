"""Synthetic Steamworks store JSON fixtures. Never connect to Steam or mutate input."""

import hashlib
import json
from copy import deepcopy

import pytest

from steampilot import localization, project, store

SHORT = "app[content][short_description]"
LONG = "app[content][about]"


@pytest.fixture
def copies(tmp_path):
    cfg = project.validate(
        {
            "title": "Local only",
            "app_id": 111,
            "store": {
                "primary": "schinese",
                "languages": ["schinese", "english"],
                "texts": {
                    "schinese": {"short": "本地短文", "long": "[b]本地长文[/b]"},
                    "english": {"short": "Local", "long": ""},
                },
                "translation_hashes": {
                    "english": {
                        "short": hashlib.sha256("本地短文".encode()).hexdigest(),
                        "achievement.A.name": "keep",
                    }
                },
            },
        }
    )
    doc = {
        "itemid": "00999",
        "appid": 111,
        "unknown": "omit this",
        "languages": {
            "schinese": {SHORT: "远程短文", LONG: "[b]本地长文[/b]", "other": "ignored"},
            "english": {SHORT: "Remote", LONG: "Long English copy"},
            "german": {SHORT: "nicht importieren"},
        },
    }
    (tmp_path / "steam-pilot.json").write_text(json.dumps(cfg))
    path = tmp_path / "copy.json"
    path.write_bytes(json.dumps(doc).encode("utf-8-sig"))
    return tmp_path, cfg, path, doc


def call(copies, action="diff", **opts):
    root, cfg, path, _doc = copies
    args = {"file": path.name, "item_id": "00999", **opts}
    return localization.run(root, cfg, action, **args)


def test_exact_changes_and_minimal_output(copies):
    root, cfg, path, _ = copies
    before = path.read_bytes()
    previous = deepcopy(cfg)
    diff = call(copies)
    assert diff["app_id_checked"] and len(diff["changes"]) == 3
    assert diff["changes"][0] == {
        "language": "schinese",
        "field": "short",
        "local": "本地短文",
        "remote": "远程短文",
    }
    assert not (root / ".steampilot").exists()
    result = call(copies, "patch", baseline=diff["baseline"])
    assert result["written"] == 2 and result["skipped_blank"] == 1
    output = root / result["path"]
    assert output.parent == root / ".steampilot/desk"
    assert json.loads(output.read_text("utf-8")) == {
        "itemid": "00999",
        "appid": 111,
        "languages": {"schinese": {SHORT: "本地短文"}, "english": {SHORT: "Local"}},
    }
    assert call(copies, "patch", baseline=diff["baseline"])["path"] == result["path"]
    assert path.read_bytes() == before and cfg == previous
    output.write_text("manually edited")
    with pytest.raises(ValueError):
        call(copies, "patch", baseline=diff["baseline"])
    assert output.read_text() == "manually edited"


def test_pull_is_proposal_and_keeps_stale_reviews(copies):
    root, cfg, path, _doc = copies
    original = deepcopy(cfg)
    original_raw = path.read_bytes()
    result = call(copies, "pull", language="schinese")
    assert result["updated"] == 1
    assert result["store"]["texts"]["schinese"]["short"] == "远程短文"
    tasks = store.run(root, {**cfg, "store": result["store"]}, "translations")
    assert any(t["key"] == "short" and t["status"] == "stale" for t in tasks["tasks"])
    result = call(copies, "pull")
    assert result["updated"] == 3 and result["store"]["texts"]["english"]["short"] == "Remote"
    assert result["store"]["translation_hashes"]["english"] == {"achievement.A.name": "keep"}
    assert "german" not in result["store"]["texts"]
    assert "ignored" not in str(result)
    assert cfg == original and project.read(root) == cfg and original_raw == path.read_bytes()
    assert not (root / ".steampilot").exists()


def test_ignore_blank_remote_and_missing_fields(copies):
    _, _, path, doc = copies
    doc["languages"]["schinese"] = {SHORT: "  \t "}
    path.write_text(json.dumps(doc))
    result = call(copies, "pull", language="schinese")
    assert result["updated"] == 0 and result["skipped_blank"] == 1
    assert result["store"]["texts"]["schinese"]["short"] == "本地短文"
    assert result["missing_fields"] == [{"language": "schinese", "field": "long"}]


def test_no_output_for_blank_or_unchanged_local(copies):
    root, _, path, doc = copies
    doc["languages"]["english"][SHORT] = "Local"
    path.write_text(json.dumps(doc))
    d = call(copies, language="english")
    out = call(copies, "patch", language="english", baseline=d["baseline"])
    assert out["written"] == 0 and out["path"] is None
    assert not (root / ".steampilot").exists()


@pytest.mark.parametrize("item", [None, 999, "", " ", "999", "00999 ", "111", True])
def test_independent_exact_string_identity(copies, item):
    with pytest.raises(ValueError):
        call(copies, item_id=item)


def test_integer_itemid_preserved_and_appid_not_invented(copies):
    root, _, path, doc = copies
    doc["itemid"] = 999
    del doc["appid"]
    path.write_text(json.dumps(doc))
    diff = call(copies, language="english", item_id="999")
    assert not diff["app_id_checked"]
    item = call(copies, "patch", language="english", item_id="999", baseline=diff["baseline"])
    assert json.loads((root / item["path"]).read_text("utf-8")) == {
        "itemid": 999,
        "languages": {"english": {SHORT: "Local"}},
    }


@pytest.mark.parametrize("bad", [False, 112, "0111", "111 ", 111.0, None])
def test_optional_appid_must_match_strictly(copies, bad):
    _, _, path, doc = copies
    doc["appid"] = bad
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        call(copies)


@pytest.mark.parametrize(
    "variation", ["bom", "metadata", "language", "project", "disk", "file", "no_baseline"]
)
def test_patch_rejects_unreviewed_changes(copies, variation):
    root, cfg, path, doc = copies
    opts = {"baseline": call(copies)["baseline"]}
    if variation == "bom":
        path.write_text(json.dumps(doc))
    elif variation == "metadata":
        doc["unknown"] = "revised"
        path.write_bytes(json.dumps(doc).encode("utf-8-sig"))
    elif variation == "language":
        opts["language"] = "english"
    elif variation == "project":
        cfg["notes"] = "new"
    elif variation == "disk":
        (root / "steam-pilot.json").write_text(json.dumps({**cfg, "notes": "revised"}))
    elif variation == "file":
        other = root / "other.json"
        other.write_bytes(path.read_bytes())
        opts["file"] = other.name
    else:
        opts.clear()
    with pytest.raises(ValueError):
        call(copies, "patch", **opts)
    assert not (root / ".steampilot").exists()


@pytest.mark.parametrize(
    "raw",
    [
        b'{"itemid":"00999","languages":{},"itemid":"00999"}',
        b'{"itemid":"00999","languages":{"english":{}}}',
        b'{"itemid":"00999","languages":{"english":{"app[content][about]":null}}}',
        b'{"itemid":"00999","languages":{"english":{"app[content][about]":"a","app[content][about]":"b"}}}',
        b'{"itemid":"00999","languages":[]}',
        b"not JSON",
        b"\xff",
    ],
)
def test_bad_template(copies, raw):
    copies[2].write_bytes(raw)
    with pytest.raises((TypeError, ValueError)):
        call(copies)
    assert copies[2].read_bytes() == raw


@pytest.mark.parametrize(
    "opts",
    [
        {"file": "../copy.json"},
        {"language": "german"},
        {"language": "missing"},
        {"file": "/copy.json"},
        {"baseline": "not allowed"},
    ],
)
def test_untrusted_inputs(copies, opts):
    with pytest.raises(ValueError):
        call(copies, **opts)


def test_invisible_text_cannot_clear_drafts(copies):
    _, _, path, doc = copies
    doc["languages"]["schinese"][SHORT] = "\ufeff\u200b   "
    path.write_text(json.dumps(doc))
    assert call(copies, "pull", language="schinese")["updated"] == 0


def test_hardlinked_source_rejected(copies):
    root, _, path, _ = copies
    alias = root / "alias.json"
    alias.hardlink_to(path)
    with pytest.raises(ValueError):
        call(copies, file=alias.name)
