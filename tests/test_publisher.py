"""Every network call here terminates at an in-memory transport."""

import json
from urllib.parse import parse_qs

import httpx
import pytest

from steampilot.publisher import run

APP = {
    "app_id": 123,
    "store": {
        "primary": "schinese",
        "achievements": [
            {"id": "B", "texts": {"schinese": {"name": "蓝", "description": "乘船"}}},
            {"id": "D", "texts": {"schinese": {"name": "本地"}}},
            {"id": "FOG", "texts": {"schinese": {"name": "雾", "description": "迷路"}}},
            {"id": "A", "texts": {"schinese": {"name": "岛", "description": "发现"}}},
            {"id": "NEW", "texts": {}},
        ],
    },
}
KEY = "publication-test-key"
FKEY = "financial-test-key"
TARGET = {
    "name": "FastTrip",
    "sort": "Ascending",
    "display": "TimeMilliSeconds",
    "trusted": True,
    "friends": True,
}
BOARD = {
    "leaderBoardID": 16,
    "leaderboardName": "FastTrip",
    "leaderBoardSortMethod": 1,
    "leaderBoardDisplayType": 3,
    "leaderBoardEntries": 23,
    "onlytrustedwrites": True,
    "onlyfriendsreads": "1",
}


@pytest.fixture(autouse=True)
def server(monkeypatch):
    monkeypatch.setenv("STEAMPILOT_APP_ID", "123")
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    monkeypatch.setenv("STEAM_PUBLISHER_KEY", KEY)
    monkeypatch.setenv("STEAM_FINANCIAL_KEY", FKEY)
    original = httpx.Client
    pending, requests = [], []

    def answer(request):
        assert pending, "Unexpected network operation"
        requests.append(request)
        assert KEY not in str(request.url) and FKEY not in str(request.url)
        response = pending.pop(0)
        if isinstance(response, BaseException):
            raise response
        return (
            response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)
        )

    def client(**opts):
        assert not opts["follow_redirects"]
        return original(transport=httpx.MockTransport(answer), **opts)

    monkeypatch.setattr(httpx, "Client", client)
    return pending, requests


def schema():
    return {
        "game": {
            "gameName": "Sky",
            "gameVersion": "7",
            "availableGameStats": {
                "achievements": [
                    {"name": "A", "displayName": "岛", "description": "发现", "hidden": 0},
                    {"name": "B", "displayName": "蓝", "description": "另一段"},
                    {"name": "C", "displayName": "远端"},
                    {"name": "FOG", "displayName": "雾", "hidden": 1},
                    {"name": "NEW", "displayName": "新岛"},
                ],
                "stats": [{"name": "METERS", "defaultvalue": 0, "displayName": "距离"}],
            },
        }
    }


def test_localized_schema(tmp_path, server):
    pending, requests = server
    pending.extend([schema(), schema()])
    x = run(tmp_path, APP, "schema", language="english")
    assert x["game_name"] == "Sky" and x["stats"] == [
        {"id": "METERS", "name": "距离", "default": 0}
    ]
    assert x["achievements"][0]["hidden"] is False
    assert requests[0].url.path == "/ISteamUserStats/GetSchemaForGame/v2/"
    assert requests[0].url.params["l"] == "english"
    y = run(tmp_path, APP, "achievements")
    assert requests[1].url.params["l"] == "schinese"
    assert y["counts"] == {
        "matching": 1,
        "local_only": 1,
        "steam_only": 1,
        "different": 1,
        "unfilled": 1,
        "unknown": 1,
    }
    assert y["rows"][1]["fields"] == ["description"]
    assert all(
        request.method == "GET" and request.headers["x-webapi-key"] == KEY for request in requests
    )


def test_players_are_public(tmp_path, server, monkeypatch):
    pending, requests = server
    monkeypatch.delenv("STEAMPILOT_SERVER")
    pending.append({"response": {"player_count": 0, "result": 1}})
    assert run(tmp_path, APP, "players")["player_count"] == 0
    assert requests[0].url.host == "api.steampowered.com"
    assert "x-webapi-key" not in requests[0].headers


def test_stats(tmp_path, server):
    pending, requests = server
    pending.append(
        {
            "response": {
                "result": 1,
                "globalstats": {"scores": {"total": "103822242216982552"}, "private": {"total": 1}},
            }
        }
    )
    data = run(tmp_path, APP, "stats", names=["scores", "coins"])
    assert data["totals"] == {"scores": "103822242216982552", "coins": None}
    assert requests[0].url.params["name[1]"] == "coins"
    assert requests[0].url.params["count"] == "2"


def test_boards_and_anonymous_entries(tmp_path, server):
    pending, requests = server
    pending.extend(
        [
            {"response": {"leaderboards": [BOARD]}},
            {
                "result": {
                    "entries": [
                        {"rank": 1, "score": -55, "steamid": "private", "details": "ignore"}
                    ]
                }
            },
        ]
    )
    info = run(tmp_path, APP, "boards", name="FastTrip")
    assert info["boards"] == [{"board_id": 16, "entries": 23, **TARGET}]
    assert requests[0].url.path == "/ISteamLeaderboards/GetLeaderboardsForGame/v2/"
    result = run(tmp_path, APP, "entries", board_id=16, count=1)
    assert result["entries"] == [{"rank": 1, "score": -55}]
    assert "private" not in json.dumps(result)
    assert requests[1].url.params["datarequest"] == "RequestGlobal"
    assert requests[1].url.params["rangeend"] == "1"


@pytest.mark.parametrize(
    "action,opts",
    [
        ("stats", {"names": []}),
        ("stats", {"names": ["X", "X"]}),
        ("stats", {"names": ["a\n"]}),
        ("entries", {"board_id": True}),
        ("entries", {"board_id": 1, "count": 101}),
        ("schema", {"language": "all"}),
        ("boards", {"url": "https://example.invalid"}),
        ("board_plan", {"name": "test", "confirm": "x"}),
        ("board_plan", {"name": "../1"}),
        ("board_plan", {**TARGET, "sort": "down"}),
        ("board_plan", {**TARGET, "display": "unknown"}),
        ("board_plan", {**TARGET, "trusted": 1}),
        ("wishlist", {"date": "2026-02-30"}),
        ("delete_board", {}),
        ("set_score", {}),
        ("set_achievement", {}),
    ],
)
def test_bad_inputs_never_call_steam(tmp_path, server, action, opts):
    with pytest.raises(ValueError):
        run(tmp_path, APP, action, **opts)
    assert not server[1]


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "Different"),
        ("sort", "Descending"),
        ("display", "TimeSeconds"),
        ("trusted", False),
        ("friends", False),
    ],
)
def test_all_settings_bound(tmp_path, server, field, value):
    plan = run(tmp_path, APP, "board_plan", **TARGET)
    assert plan["dry_run"] and plan == {
        **run(tmp_path, APP, "create_board", **TARGET),
        "action": "board_plan",
    }
    with pytest.raises(ValueError, match="确认短语"):
        run(tmp_path, APP, "create_board", confirm=plan["confirmation"], **{**TARGET, field: value})
    assert not server[1]


@pytest.mark.parametrize(
    "setting", ["STEAMPILOT_SERVER", "STEAMPILOT_APP_ID", "STEAM_PUBLISHER_KEY"]
)
def test_server_gate(tmp_path, server, monkeypatch, setting):
    monkeypatch.delenv(setting)
    confirmation = run(tmp_path, APP, "board_plan", **TARGET)["confirmation"]
    with pytest.raises(ValueError):
        run(tmp_path, APP, "create_board", confirm=confirmation, **TARGET)
    assert not server[1]


@pytest.mark.parametrize("app", [{"app_id": 124}, {"app_id": 480}, {**APP, "sample": True}])
def test_other_apps_rejected(tmp_path, server, app):
    confirmation = run(tmp_path, app, "board_plan", **TARGET)["confirmation"]
    with pytest.raises(ValueError):
        run(tmp_path, app, "create_board", confirm=confirmation, **TARGET)
    assert not server[1]


def create(tmp_path):
    token = run(tmp_path, APP, "board_plan", **TARGET)["confirmation"]
    return run(tmp_path, APP, "create_board", confirm=token, **TARGET)


@pytest.mark.parametrize(
    ("response", "expected"),
    [(BOARD, "existing"), ({**BOARD, "onlyfriendsreads": False}, "conflict")],
)
def test_existing_never_posts(tmp_path, server, response, expected):
    pending, requests = server
    pending.append({"response": {"leaderboards": [response]}})
    data = create(tmp_path)
    assert data["status"] == expected and not data["post_sent"]
    assert [x.method for x in requests] == ["GET"]


def test_confirmed_creation_with_readback(tmp_path, server):
    pending, requests = server
    pending.extend(
        [
            {"response": {"leaderboards": []}},
            {"result": {"result": 1, "leaderboard": {"leaderboardid": 16, "name": "FastTrip"}}},
            {"response": {"leaderboards": [BOARD]}},
        ]
    )
    created = create(tmp_path)
    assert created["status"] == "verified" and created["board"]["board_id"] == 16
    assert [x.method for x in requests] == ["GET", "POST", "GET"]
    assert requests[1].url.path == "/ISteamLeaderboards/FindOrCreateLeaderboard/v2/"
    assert parse_qs(requests[1].content.decode()) == {
        "appid": ["123"],
        "name": ["FastTrip"],
        "sortmethod": ["Ascending"],
        "displaytype": ["TimeMilliSeconds"],
        "createifnotfound": ["1"],
        "onlytrustedwrites": ["1"],
        "onlyfriendsreads": ["1"],
    }


@pytest.mark.parametrize(
    "last",
    [
        {"response": {"leaderboards": []}},
        {"response": {"leaderboards": [{**BOARD, "leaderBoardID": 42}]}},
        httpx.ReadTimeout(KEY),
    ],
)
def test_readback_failure_is_not_success(tmp_path, server, last):
    pending, requests = server
    pending.extend(
        [{"response": {"leaderboards": []}}, {"result": {"result": 1, "leaderboard": BOARD}}, last]
    )
    result = create(tmp_path)
    assert not result["ok"] and result["post_sent"] and result["status"] == "unverified"
    assert [r.method for r in requests].count("POST") == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"location": "https://example.invalid/" + KEY}),
        httpx.Response(403, text=KEY),
        httpx.ReadTimeout(KEY),
        httpx.Response(200, text="invalid" + KEY),
        {"response": {"leaderboards": [BOARD], "private": KEY}},
        {"response": {"result": 2, "message": KEY}},
        {"response": {"leaderboards": [BOARD], "appid": 124}},
        {"response": {"unknown": []}},
    ],
)
def test_invalid_initial_read_never_posts_or_echoes(tmp_path, server, response, caplog):
    pending, requests = server
    pending.append(response)
    with pytest.raises(ValueError) as exc:
        create(tmp_path)
    assert [x.method for x in requests] == ["GET"]
    assert KEY not in str(exc.value) + caplog.text


def test_wishlist_needs_own_key(tmp_path, server, monkeypatch):
    monkeypatch.delenv("STEAM_FINANCIAL_KEY")
    with pytest.raises(ValueError, match="STEAM_FINANCIAL_KEY"):
        run(tmp_path, APP, "wishlist", date="2026-12-12")
    assert not server[1]


def test_financial_read_bound_to_app_and_day(tmp_path, server):
    pending, requests = server
    pending.extend(
        [
            {
                "response": {
                    "appid": 123,
                    "date": "2026-12-12",
                    "wishlist_summary": {"wishlist_adds": 8, "wishlist_deletes": 0},
                    "country_summary": [
                        {"country_code": "CN", "summary_actions": {"wishlist_adds": 3}}
                    ],
                    "language_summary": [
                        {"language_name": "English", "summary_actions": {"wishlist_adds": 4}}
                    ],
                    "internal": "ignored",
                }
            },
            {"response": {"app_min_date": "2026-12-10"}},
            {
                "response": {
                    "appid": 123,
                    "date": "2026-12-13",
                    "wishlist_summary": {"wishlist_adds": 8},
                }
            },
        ]
    )
    result = run(tmp_path, APP, "wishlist", date="2026-12-12")
    assert result["summary"]["adds"] == 8 and result["summary"]["gifts"] is None
    assert result["language_summary"][0]["adds"] == 4
    assert "ignored" not in str(result)
    assert requests[0].headers["x-webapi-key"] == FKEY
    assert json.loads(requests[0].url.params["input_json"]) == {"appid": 123, "date": "2026-12-12"}
    assert not run(tmp_path, APP, "wishlist", date="2026-01-01")["available"]
    with pytest.raises(ValueError):
        run(tmp_path, APP, "wishlist", date="2026-12-12")
