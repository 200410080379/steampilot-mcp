"""Store handoff and receipt lifecycle. No browser, Steam account or network."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest

from steampilot import project, studio
from steampilot.common import CONFIG, atomic, pretty
from steampilot.service import Workspace

APP = 123456
PRIVATE = "not-for-the-handoff"


@pytest.fixture
def cfg(tmp_path):
    config = project.validate(
        {
            "title": "返航",
            "app_id": APP,
            "store": {
                "primary": "schinese",
                "languages": ["schinese", "english", "japanese"],
                "texts": {
                    "schinese": {
                        "short": "中文短文案",
                        "long": "正文第一行\n正文第二行",
                    },
                    "english": {"short": "English short copy", "long": ""},
                },
                "assets": {"header": f"{PRIVATE}/header.png"},
                "achievements": [{"id": "ACH_FIRST", "texts": {"english": {"name": PRIVATE}}}],
            },
            "build": {"branch": PRIVATE},
            "notes": PRIVATE,
        }
    )
    atomic(tmp_path / CONFIG, pretty(config))
    return config


def _receipt(cfg, **changes):
    return {
        "format": "steampilot.receipt.v1",
        "app_id": cfg["app_id"],
        "revision": project.revision(cfg),
        "language": "schinese",
        "field": "short",
        "checked_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        "matches": True,
        "mode": "checked",
        **changes,
    }


def _state(root, cfg):
    return {
        (r["language"], r["field"]): r["status"] for r in studio.run(root, cfg, "status")["fields"]
    }


def test_export_only_selected_public_copy_and_current_identity(tmp_path, cfg):
    file = tmp_path / CONFIG
    before = file.read_bytes()
    result = studio.run(tmp_path, cfg, "export")
    assert result["path"] == ".steampilot/desk/steamworks-draft.json"
    path = tmp_path / result["path"]
    all_text = json.loads(path.read_text(encoding="utf-8"))
    assert all_text == {
        "format": "steampilot.store.v1",
        "sample": False,
        "title": "返航",
        "app_id": APP,
        "revision": project.revision(cfg),
        "primary": "schinese",
        "texts": {
            "schinese": {"short": "中文短文案", "long": "正文第一行\n正文第二行"},
            "english": {"short": "English short copy", "long": ""},
            "japanese": {"short": "", "long": ""},
        },
    }
    request = studio.run(tmp_path, cfg, "export", language="english")
    assert request["languages"] == ["english"]
    selected = json.loads(path.read_text(encoding="utf-8"))
    assert selected == {
        **all_text,
        "primary": "english",
        "texts": {"english": all_text["texts"]["english"]},
    }
    assert PRIVATE not in pretty([request, selected, all_text])
    assert file.read_bytes() == before
    for unsupported in ("japanese", "french", "../../unexpected"):
        with pytest.raises(ValueError):
            studio.run(tmp_path, cfg, "export", language=unsupported)
        assert json.loads(path.read_text(encoding="utf-8")) == selected


def test_status_contains_no_copy_and_opens_no_live_services(tmp_path, cfg):
    result = studio.run(tmp_path, cfg, "status")
    assert _state(tmp_path, cfg) == {
        ("schinese", "short"): "unchecked",
        ("schinese", "long"): "unchecked",
        ("english", "short"): "unchecked",
        ("english", "long"): "empty",
        ("japanese", "short"): "empty",
        ("japanese", "long"): "empty",
    }
    assert not (tmp_path / ".steampilot").exists()
    assert not any(
        secret in pretty(result) for secret in [PRIVATE, "中文短文案", "English short copy"]
    )
    assert (
        f"https://partner.steamgames.com/admin/game/editbyappid/{APP}" in result["links"].values()
    )
    for url in result["links"].values():
        parts = urlsplit(url)
        assert (parts.scheme, parts.netloc) == ("https", "partner.steamgames.com")
        assert not parts.query and not parts.fragment and parts.path.endswith(f"/{APP}")


def test_receipts_are_separate_per_field_language_and_application(tmp_path, cfg):
    space = Workspace(tmp_path)
    current = space.run("studio.receipt", receipt=_receipt(cfg))
    assert current["ok"] and current["record"]["mode"] == "checked"
    space.run("studio.receipt", receipt=_receipt(cfg, field="long", mode="filled", matches=False))
    space.run("studio.receipt", receipt=_receipt(cfg, language="english"))
    status = _state(tmp_path, cfg)
    assert status["schinese", "short"] == "match"
    assert status["schinese", "long"] == "different"
    assert status["english", "short"] == "match"
    assert status["english", "long"] == "empty"
    base = tmp_path / ".steampilot" / "desk" / "receipts"
    stored = list(base.rglob("*.json"))
    assert len(stored) == 3
    for receipt in stored:
        raw = json.loads(receipt.read_text(encoding="utf-8"))
        assert set(raw) == set(_receipt(cfg))
        assert PRIVATE not in pretty(raw)
        assert raw["app_id"] == APP
    other = {**cfg, "app_id": APP + 1}
    assert _state(tmp_path, other)["schinese", "short"] == "unchecked"
    assert project.read(tmp_path) == cfg


def test_old_revision_is_visible_but_not_importable(tmp_path, cfg):
    ticket = _receipt(cfg)
    studio.run(tmp_path, cfg, "receipt", receipt=ticket)
    revised = {**cfg, "title": "更名后"}
    atomic(tmp_path / CONFIG, pretty(revised))
    assert _state(tmp_path, revised)["schinese", "short"] == "stale"
    with pytest.raises(ValueError):
        studio.run(tmp_path, revised, "receipt", receipt=ticket)
    with pytest.raises(ValueError):
        studio.run(tmp_path, cfg, "receipt", receipt=ticket)
    assert _state(tmp_path, revised)["schinese", "short"] == "stale"
    studio.run(
        tmp_path,
        revised,
        "receipt",
        receipt=_receipt(revised, checked_at=datetime.now(UTC).isoformat()),
    )
    assert _state(tmp_path, revised)["schinese", "short"] == "match"


def test_newer_receipt_cannot_be_replaced_by_older_one(tmp_path, cfg):
    current = _receipt(cfg, matches=False)
    studio.run(tmp_path, cfg, "receipt", receipt=current)
    old = _receipt(cfg, checked_at=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    with pytest.raises(ValueError):
        studio.run(tmp_path, cfg, "receipt", receipt=old)
    assert _state(tmp_path, cfg)["schinese", "short"] == "different"


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "steampilot.store.v1"},
        {"app_id": APP + 1},
        {"app_id": str(APP)},
        {"revision": "a" * 64},
        {"language": "japanese"},
        {"language": "spanish"},
        {"language": "../schinese"},
        {"field": "title"},
        {"mode": "saved"},
        {"matches": "true"},
        {"matches": 1},
        {"checked_at": "not a time"},
        {"checked_at": "2026-01-01T00:00:00"},
        {"checked_at": "9999-01-01T00:00:00Z"},
        {"source": PRIVATE},
        {"url": "https://example.test/"},
        {"sample": False},
    ],
)
def test_receipt_rejects_ambiguous_or_extra_data(tmp_path, cfg, changes):
    with pytest.raises(ValueError) as error:
        studio.run(tmp_path, cfg, "receipt", receipt=_receipt(cfg, **changes))
    assert PRIVATE not in str(error.value)
    assert not list((tmp_path / ".steampilot").rglob("*.json"))
    assert project.read(tmp_path) == cfg


def test_corrupt_receipt_or_wrong_filename_is_never_a_match(tmp_path, cfg):
    ticket = _receipt(cfg)
    studio.run(tmp_path, cfg, "receipt", receipt=ticket)
    path = next((tmp_path / ".steampilot").rglob("*.json"))
    for value in (
        "{",
        pretty({**ticket, "language": "english"}),
        pretty({**ticket, "field": "long"}),
    ):
        atomic(path, value)
        assert _state(tmp_path, cfg)["schinese", "short"] == "invalid"


@pytest.mark.parametrize(
    "appid,sample",
    [(480, False), (0, False), (999900, False), (999901, False), (999902, False), (APP, True)],
)
def test_unassigned_ids_and_sample_copy_only(tmp_path, cfg, appid, sample):
    data = {**cfg, "app_id": appid, "sample": sample}
    atomic(tmp_path / CONFIG, pretty(data))
    assert not studio.run(tmp_path, data, "status")["links"]
    if sample:
        result = studio.run(tmp_path, data, "export")
        assert json.loads((tmp_path / result["path"]).read_text(encoding="utf-8"))["sample"]
    else:
        with pytest.raises(ValueError):
            studio.run(tmp_path, data, "export")
    with pytest.raises(ValueError):
        studio.run(tmp_path, data, "receipt", receipt=_receipt(data))


def test_readonly_never_writes_and_no_arbitrary_receipt_path(tmp_path, cfg):
    readonly = Workspace(tmp_path, readonly=True)
    assert "studio.status" in readonly.enabled()
    assert not {"studio.export", "studio.receipt"}.intersection(readonly.enabled())
    assert readonly.run("studio.status")["revision"] == project.revision(cfg)
    with pytest.raises(ValueError):
        readonly.run("studio.export")
    with pytest.raises(ValueError):
        readonly.run("studio.receipt", receipt=_receipt(cfg))
    with pytest.raises(ValueError):
        Workspace(tmp_path).run("studio.receipt", receipt=_receipt(cfg), path="../other.json")
    assert not (tmp_path / ".steampilot").exists()


def test_same_timestamp_is_idempotent_and_conflicts_do_not_overwrite(tmp_path, cfg):
    ticket = _receipt(cfg)
    saved = studio.run(tmp_path, cfg, "receipt", receipt=ticket)
    assert studio.run(tmp_path, cfg, "receipt", receipt=ticket) == saved
    with pytest.raises(ValueError):
        studio.run(tmp_path, cfg, "receipt", receipt={**ticket, "matches": False})
    assert _state(tmp_path, cfg)["schinese", "short"] == "match"


def test_invalid_hash_and_duplicate_json_keys_are_not_stale(tmp_path, cfg):
    ticket = _receipt(cfg)
    studio.run(tmp_path, cfg, "receipt", receipt=ticket)
    path = next((tmp_path / ".steampilot").rglob("*.json"))
    for text in (
        pretty({**ticket, "revision": "not-a-version"}),
        '{"matches":false,' + pretty(ticket)[1:],
    ):
        atomic(path, text)
        assert _state(tmp_path, cfg)["schinese", "short"] == "invalid"
        with pytest.raises(ValueError):
            studio.run(tmp_path, cfg, "receipt", receipt=ticket)


def test_export_respects_js_utf16_limits_and_keeps_last_good_bundle(tmp_path, cfg):
    row = cfg["store"]["texts"]["schinese"]
    row["long"] = "😀" * 50_000
    result = studio.run(tmp_path, cfg, "export")
    path = tmp_path / result["path"]
    previous = path.read_bytes()
    for bad in ["😀" * 50_000 + "!", "a" * 100_001, "bad\x00", "bad\u202e"]:
        row["long"] = bad
        with pytest.raises(ValueError):
            studio.run(tmp_path, cfg, "export")
        assert path.read_bytes() == previous
    assert studio.run(tmp_path, cfg, "export", language="english")["languages"] == ["english"]


def test_cli_handles_local_receipt_files_only(tmp_path, cfg):
    from steampilot.cli import execute, parser

    cli = parser()

    def call(*args):
        parsed = cli.parse_args(["--project", str(tmp_path), "studio", *args])
        return execute(parsed)

    assert call("export", "--language", "english")["languages"] == ["english"]
    ticket = _receipt(cfg)
    filename = tmp_path / "单项回执.json"
    for content in ('{"matches":false,' + pretty(ticket)[1:], pretty(ticket) + " " * 4096, "[]"):
        atomic(filename, content)
        with pytest.raises(ValueError):
            call("receipt", "--receipt", filename.name)
    atomic(filename, pretty(ticket))
    atomic(tmp_path / "bad.txt", pretty(ticket))
    for bad in ("bad.txt", "../outside.json", str(filename.resolve())):
        with pytest.raises(ValueError):
            call("receipt", "--receipt", bad)
    result = call("receipt", "--receipt", filename.name)
    assert result["record"] == ticket
    assert [v["status"] for v in call("status")["fields"]].count("match") == 1
