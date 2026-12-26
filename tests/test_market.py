"""Public market reads are mocked, including missing regional data and language fallback."""

import json

import pytest

from steampilot import market


@pytest.fixture
def draft():
    return {
        "title": "A & B",
        "kind": "game",
        "app_id": 620,
        "platforms": ["windows", "macos"],
        "store": {
            "texts": {
                "schinese": {"short": "开船回家", "long": "[b]海风[/b] 和灯塔"},
                "english": {"short": "Sail home!"},
            },
            "screenshots": ["s1.png", "s2.png"],
            "trailers": ["clip.mp4"],
        },
    }


@pytest.fixture
def steam(monkeypatch):
    calls = []
    replies = {
        (620, "store"): {
            "name": "A &amp; B",
            "type": "game",
            "short_description": "开船回家",
            "about_the_game": "<p><b>海风</b> 和灯塔</p><script>doSomeWork()</script>",
            "platforms": {"windows": True, "mac": True, "linux": False},
            "media_counts": {"screenshots": 2, "movies": 1},
            "genres": [{"description": "解谜"}],
            "price_overview": {
                "currency": "USD",
                "final_formatted": "$1.99",
                "discount_percent": 50,
            },
        },
        (620, "reviews"): {
            "sample_size": 5,
            "positive": 4,
            "negative": 1,
            "negative_topics": [{"topic": "联机", "count": 1, "example_ids": ["sensitive-user"]}],
            "steam_query_summary": {"total_reviews": 200, "review_score_desc": "Positive"},
        },
    }

    def fake(root, cfg, action, **opts):
        assert set(cfg) == {"app_id"} and type(cfg["app_id"]) is int
        assert action in {"store", "reviews"}
        calls.append((cfg["app_id"], action, opts))
        result = replies.get((cfg["app_id"], action))
        if result is None:
            raise ValueError("sensitive-network-information")
        return result

    monkeypatch.setattr(market.partner, "run", fake)
    return calls, replies


def test_exact_match_without_side_effects(tmp_path, draft, steam):
    before = json.dumps(draft)
    result = market.run(tmp_path, draft, "verify")
    assert result["ok"] and result["status"] == "match"
    assert result["counts"]["matching"] == 9 and not result["differences"]
    assert "doSomeWork" not in json.dumps(result)
    assert steam[0] == [(620, "store", {"language": "schinese", "country": "US"})]
    assert before == json.dumps(draft)
    assert not list(tmp_path.iterdir())


def test_fallback_unknown_and_empty_paths_are_separate(tmp_path, draft, steam):
    page = steam[1][620, "store"]
    page.update(short_description="Sail home!", platforms={"mac": False, "windows": True})
    page["media_counts"]["screenshots"] = 0
    draft["store"]["trailers"] = []
    result = market.run(tmp_path, draft, "verify")
    assert result["status"] == "different"
    assert {item["field"] for item in result["differences"]} == {
        "store.screenshots.count",
        "platforms.macos",
    }
    assert all({"field", "expected", "actual"} <= set(x) for x in result["differences"])
    assert result["possible_fallback"][0]["field"] == "store.texts.schinese.short"
    assert result["unknown"][0]["field"] == "platforms.linux"
    assert result["unfilled"][0]["field"] == "store.trailers.count"


def test_unknown_local_translation_does_not_reuse_primary(tmp_path, draft, steam):
    data = market.run(tmp_path, draft, "verify", language="german", country="de")
    assert data["status"] == "incomplete" and data["counts"]["unfilled"] == 2
    assert steam[0][0][-1] == {"language": "german", "country": "DE"}


def test_long_description_excerpt_and_missing_public_field(tmp_path, draft, steam):
    draft["store"]["texts"]["schinese"]["long"] = "风" * 800 + "终章"
    page = steam[1][620, "store"]
    page["about_the_game"] = "风" * 800 + "序章"
    page["short_description"] = None
    data = market.run(tmp_path, draft, "verify")
    assert data["differences"][0]["actual"].endswith("序章")
    assert len(data["differences"][0]["expected"]) < 430
    assert data["counts"]["unknown"] == 1


def test_demo_without_page_checks_base_only(tmp_path, draft, steam):
    draft.update(kind="demo", base_app_id=400)
    draft["store"]["separate_demo_page"] = False
    steam[1][400, "store"] = {"demos": [{"appid": 620}], "name": "Different title"}
    result = market.run(tmp_path, draft, "verify")
    assert result["status"] == "match" and result["counts"]["matching"] == 1
    assert result["public_app_id"] == 400
    assert steam[0][0][0] == 400 and len(steam[0]) == 1


def test_unavailable_is_not_page_removal(tmp_path, draft, steam):
    draft["app_id"] = 400
    out = market.run(tmp_path, draft, "verify")
    assert not out["ok"] and out["status"] == "unavailable"
    assert not out["differences"] and out["unknown"]
    assert len(steam[0]) == 1 and "sensitive" not in str(out)


def test_partial_failure_does_not_hide_other_app(tmp_path, steam):
    calls, replies = steam
    replies[400, "store"] = {"name": "B", "media_counts": {"screenshots": 4}, "is_free": True}
    replies[123, "reviews"] = {"sample_size": 0, "positive": 0, "negative": 0}
    result = market.run(tmp_path, {}, "compare", apps=["400", "123", "620", "999"], country="jp")
    assert result["ok"]
    assert [item["status"] for item in result["rows"]] == [
        "partial",
        "partial",
        "ok",
        "unavailable",
    ]
    assert len(calls) == 8 and all("country" not in o for _, a, o in calls if a == "reviews")
    assert result["rows"][0]["store"]["price"] is None
    assert result["rows"][1]["reviews"]["sample_positive_pct"] is None
    assert result["rows"][2]["reviews"]["sample_positive_pct"] == 80
    assert result["rows"][2]["reviews"]["query_total"] == 200
    assert result["rows"][2]["store"]["genres"] == ["解谜"]
    assert result["summary"]["platforms"]["macos"] == {"supported": 1, "known": 1}
    assert result["summary"]["media"]["screenshots"] == {"median": 3.0, "known": 2}
    assert "sensitive" not in str(result)


def test_skip_duplicates_and_invalid_without_retry(tmp_path, steam):
    result = market.run(tmp_path, {}, "compare", apps=["620", "620", "0", "-5", "4294967296"])
    assert len(steam[0]) == 2 and result["summary"]["store_count"] == 1
    assert [r["status"] for r in result["rows"]].count("skipped") == 4


def test_counts_are_by_app_and_unknown_review_totals_are_not_zero(tmp_path, steam):
    steam[1][400, "reviews"] = {
        "sample_size": 4,
        "positive": 0,
        "negative": 4,
        "negative_topics": [{"topic": "联机", "count": 2}, {"topic": "联机", "count": 1}],
    }
    result = market.run(tmp_path, {}, "compare", apps=["400", "620"])
    assert result["summary"]["negative_topics"] == [{"topic": "联机", "apps": 2}]
    assert result["rows"][0]["reviews"]["query_total"] is None


@pytest.mark.parametrize(
    "opts",
    [
        {"apps": []},
        {"apps": ["1"] * 6},
        {"apps": [1]},
        {"apps": ["1"], "language": "all"},
        {"apps": ["1"], "country": "US?"},
        {"apps": ["1"], "url": "https://invalid"},
    ],
)
def test_bad_options_never_request(tmp_path, steam, opts):
    with pytest.raises(ValueError):
        market.run(tmp_path, {}, "compare", **opts)
    assert not steam[0]


def test_offline_sample_never_requests(tmp_path, draft, steam):
    with pytest.raises(ValueError):
        market.run(tmp_path, {**draft, "sample": True}, "verify")
    assert not steam[0]
