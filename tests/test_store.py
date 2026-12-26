from __future__ import annotations

import csv
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PIL import Image

from steampilot import store


@pytest.fixture
def game():
    return {
        "kind": "game",
        "title": "Star",
        "game_languages": ["schinese", "english", "japanese"],
        "store": {
            "languages": ["schinese", "english"],
            "primary": "schinese",
            "features": ["挑战关卡"],
            "full_only": ["合作"],
            "texts": {"schinese": {"short": "=挑战!", "long": "本作包含\n合作模式。"}},
            "achievements": [
                {"id": "FIRST", "texts": {"schinese": {"name": "第一步", "description": "通关"}}}
            ],
        },
    }


def issues(tmp_path, game):
    return {x["code"].removeprefix("store."): x for x in store.audit(tmp_path, game)}


def test_draft_and_demo_claim_do_not_invent_features(tmp_path, game):
    before = deepcopy(game)
    draft = store.run(tmp_path, game, "draft")
    assert "挑战关卡" in draft["texts"]["schinese"]["long"]
    assert "合作" not in str(draft)
    assert "demo_claim" not in issues(tmp_path, game)
    assert game == before
    game["kind"] = "demo"
    game["store"]["features"].append("合作")
    results = issues(tmp_path, game)
    assert results["demo_claim"]["level"] == "warn"
    assert results["demo_claim"]["path"] == "store.texts.schinese.long"
    assert results["demo_conflict"]["level"] == "error"
    assert {"screenshots", "trailer", "missing_text", "language_coverage"} <= results.keys()
    game["store"]["separate_demo_page"] = False
    result = issues(tmp_path, game)
    assert "screenshots" not in result and "trailer" not in result
    assert result["missing_asset"]["level"] == "manual"


def test_links_format_and_limit(tmp_path, game):
    game["store"]["texts"]["english"] = {
        "short": "[b]Now available[/b]" + "x" * 300,
        "long": "https://example.org",
    }
    results = issues(tmp_path, game)
    assert results["length"]["level"] == results["short_style"]["level"] == "warn"
    assert results["link"]["level"] == "error"
    assert results["link"]["url"].endswith("/page/description?l=schinese")
    game["store"]["texts"]["english"]["long"] = "[img]https://example.org/img.png[/img]"
    assert "link" not in issues(tmp_path, game)


def _sheet(tmp_path, game):
    result = store.run(tmp_path, game, "export")
    with (tmp_path / result["path"]).open("r", encoding="utf-8-sig", newline="") as f:
        return result["path"], list(csv.reader(f))


def _replace(path, data):
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(data)


def test_achievement_translation_roundtrip_and_source_edits(tmp_path, game):
    path, rows = _sheet(tmp_path, game)
    assert rows[1][2] == "'=挑战!"
    assert rows[2][2] == "本作包含\n合作模式。"
    assert rows[3][1] == "achievement.FIRST.name"
    tasks = store.run(tmp_path, game, "translations", language="english", limit=2)
    assert len(tasks["tasks"]) == 2 and tasks["total"] == 4
    for idx, row in enumerate(rows[1:]):
        row[-1] = ["Try!", "Play\ntogether!", "First step", "Win"][idx]
    _replace(tmp_path / path, rows)
    imported = store.run(tmp_path, game, "import", path=path)
    assert imported["updated"] == 4
    assert "english" not in game["store"]["texts"]
    game["store"] = imported["store"]
    assert game["store"]["achievements"][0]["texts"]["english"]["name"] == "First step"
    assert store.run(tmp_path, game, "translations")["total"] == 0
    game["store"]["texts"]["schinese"]["short"] = "变更"
    assert store.run(tmp_path, game, "translations")["tasks"][0]["status"] == "stale"
    assert issues(tmp_path, game)["stale"]["path"] == "store.texts.english.short"
    with pytest.raises(ValueError, match="原文"):
        store.run(tmp_path, game, "import", path=path)
    _sheet(tmp_path, game)
    assert list((tmp_path / path).parent.glob("translations-*.csv"))
    assert store.run(tmp_path, game, "import", path=path)["updated"] == 0
    assert "stale" in issues(tmp_path, game)


@pytest.mark.parametrize("invalid", ["duplicate", "source", "new_field", "path", "nul"])
def test_bad_sheet_is_all_or_nothing(tmp_path, game, invalid):
    path, rows = _sheet(tmp_path, game)
    rows[1][-1] = "Changed"
    before = deepcopy(game)
    if invalid == "duplicate":
        rows.append(rows[-1])
    elif invalid == "source":
        rows[-1][0] = "schinese"
    elif invalid == "new_field":
        rows[-1][1] = "features"
    elif invalid == "nul":
        rows[-1][-1] = "bad\0value"
    _replace(tmp_path / path, rows)
    with pytest.raises(ValueError):
        store.run(tmp_path, game, "import", path="../bad.csv" if invalid == "path" else path)
    assert game == before


@pytest.mark.parametrize(
    "bad",
    [
        {"languages": ["english", "english"]},
        {"achievements": [{}]},
        {"assets": {"x": 0}},
        {"texts": {"english": {"short": []}}},
    ],
)
def test_bad_config_returns_diagnostic(tmp_path, game, bad):
    game["store"].update(bad)
    assert "config" in issues(tmp_path, game)


def test_image_dimensions_alpha_and_duplicates(tmp_path, game):
    Image.new("RGB", (700, 900)).save(tmp_path / "bad.png")
    Image.new("RGB", (1280, 510)).save(tmp_path / "logo.png")
    game["store"].update(
        assets={"header": "bad.png", "library_logo": "logo.png"}, screenshots=["bad.png"] * 5
    )
    result = issues(tmp_path, game)
    assert {
        "asset_size",
        "duplicate",
        "screenshot_size",
        "logo_alpha",
        "unique_shots",
    } <= result.keys()
    assert "logo_size" not in result
    (tmp_path / "bad.png").write_bytes(b"not an image")
    assert issues(tmp_path, game)["image"]["level"] == "error"


def test_resize_and_validate_all_targets(tmp_path, game):
    Image.new("RGB", (1400, 1000), "orange").save(tmp_path / "source.png")
    logo = Image.new("RGBA", (1280, 450), (0, 0, 0, 0))
    logo.putpixel((0, 0), (1, 2, 3, 255))
    logo.save(tmp_path / "logo.png")
    Image.new("RGB", (3840, 1240)).save(tmp_path / "bg.png")
    result = store.run(
        tmp_path,
        game,
        "resize",
        source="source.png",
        hero="bg.png",
        logo="logo.png",
        icon="source.png",
    )
    assert set(result["assets"]) == set(store.SIZES)
    game["store"]["assets"] = result["assets"]
    assert not (
        {"image", "missing_asset", "image_format", "asset_size", "extension", "logo_alpha"}
        & issues(tmp_path, game).keys()
    )
    for name, rel in result["assets"].items():
        with Image.open(tmp_path / rel) as image:
            assert image.size == ((1280, 450) if name == "library_logo" else store.SIZES[name])
    with pytest.raises(ValueError):
        store.run(tmp_path, game, "resize", source=result["assets"]["header"])


def test_upscale_optin_and_ignore_external_images(tmp_path, game):
    Image.new("RGB", (8, 8)).save(tmp_path / "tiny.png")
    assert store.run(tmp_path, game, "resize", source="tiny.png")["assets"] == {}
    assert len(store.run(tmp_path, game, "resize", source="tiny.png", upscale=True)["assets"]) == 6
    with pytest.raises(ValueError):
        store.run(tmp_path, game, "resize", source="../tiny.png")
    game["store"]["screenshots"] = ["../tiny.png"]
    assert "image" in issues(tmp_path, game)


def test_ffprobe_skips_local_program(tmp_path, game, monkeypatch):
    (tmp_path / "test.mp4").write_bytes(b"fixture")
    game["store"]["trailers"] = ["test.mp4"]
    monkeypatch.setattr(store.shutil, "which", lambda _: str(tmp_path / "ffprobe"))
    monkeypatch.setattr(store.subprocess, "run", lambda *a, **k: pytest.fail("untrusted program"))
    assert issues(tmp_path, game)["probe_missing"]["level"] == "manual"


def test_video_probe_diagnostics(tmp_path, game, monkeypatch):
    (tmp_path / "test.mp4").write_bytes(b"fixture")
    game["store"]["trailers"] = ["test.mp4"]
    monkeypatch.setattr(store.shutil, "which", lambda _: str(tmp_path.parent / "ffprobe"))
    clip = {
        "codec_type": "video",
        "width": 1920,
        "height": 1080,
        "codec_name": "h264",
        "avg_frame_rate": "30000/1001",
        "bit_rate": "8100000",
    }
    data = {"streams": [clip]}

    def fake(argv, **kwargs):
        assert argv[-1] == "fd:"
        assert kwargs["stdin"].read() == b"fixture"
        assert argv[argv.index("-enable_drefs") + 1] == "0"
        assert argv[argv.index("-use_absolute_path") + 1] == "0"
        assert argv[argv.index("-f") + 1] == "mov"
        assert "-format_whitelist" in argv
        assert argv[argv.index("-protocol_whitelist") + 1] == "fd"
        assert not kwargs.get("shell", False) and kwargs["timeout"] == 20
        return SimpleNamespace(stdout=json.dumps(data))

    monkeypatch.setattr(store.subprocess, "run", fake)
    flags = {"fps", "codec", "frame_size", "bitrate", "audio", "probe_failed", "no_video"}
    assert not flags.intersection(issues(tmp_path, game))
    clip.update(avg_frame_rate="24/1", bit_rate="1000", width=720, codec_name="vp9")
    data["streams"].append({"codec_type": "audio", "codec_name": "opus"})
    assert {"fps", "codec", "frame_size", "bitrate", "audio"} <= issues(tmp_path, game).keys()
    clip["disposition"] = {"attached_pic": 1}
    assert "no_video" in issues(tmp_path, game)


def test_sheet_cannot_silently_replace_concurrent_edits(tmp_path, game):
    game["store"]["texts"]["english"] = {"short": "Old"}
    path, rows = _sheet(tmp_path, game)
    game["store"]["texts"]["english"]["short"] = "New"
    rows[1][-1] = "External"
    _replace(tmp_path / path, rows)
    with pytest.raises(ValueError, match="目标译文"):
        store.run(tmp_path, game, "import", path=path)
    path, rows = _sheet(tmp_path, game)
    rows[1][rows[0].index("reviewed")] = "yes"
    _replace(tmp_path / path, rows)
    result = store.run(tmp_path, game, "import", path=path)
    assert result["updated"] == 1
    assert result["store"]["translation_hashes"]["english"]["short"] == rows[1][3]


def test_no_playlist_or_unreadable_fallback(tmp_path, game, monkeypatch):
    (tmp_path / "playlist.m3u8").write_text("#EXTM3U\n")
    game["store"]["trailers"] = ["playlist.m3u8"]
    monkeypatch.setattr(store.subprocess, "run", lambda *a, **k: pytest.fail("playlist"))
    assert "container" in issues(tmp_path, game)
