"""Only in-memory HTTP adapters. No Steam accounts or network are required."""

import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from steampilot import partner, project

APP = {"app_id": 123, "build": {"branch": "qa"}}
SECRET = "only-for-mock-transport"


@pytest.fixture(autouse=True)
def sandbox(monkeypatch):
    """Fail closed even if the machine running the tests has its own publisher key."""
    monkeypatch.delenv("STEAMPILOT_SERVER", raising=False)
    monkeypatch.delenv("STEAM_PUBLISHER_KEY", raising=False)
    original = httpx.Client
    pending = []
    requests = []

    def reply(request):
        requests.append(request)
        assert pending, "unexpected HTTP request"
        return pending.pop(0)

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        if pending and pending[0].headers.get("X-Private-Test"):
            assert kwargs["trust_env"] is False
        return original(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    return pending, requests


@pytest.fixture
def server(monkeypatch, sandbox):
    monkeypatch.setenv("STEAMPILOT_SERVER", "1")
    monkeypatch.setenv("STEAM_PUBLISHER_KEY", SECRET)
    return sandbox


@pytest.mark.parametrize("action", ["builds", "branches", "depots"])
def test_publisher_server_only(tmp_path, action, monkeypatch, sandbox):
    with pytest.raises(ValueError, match="安全服务端"):
        partner.run(tmp_path, {**APP, "publisher_key": "ignored"}, action)
    monkeypatch.setenv("STEAM_PUBLISHER_KEY", SECRET)
    with pytest.raises(ValueError, match="安全服务端"):
        partner.run(tmp_path, APP, action)
    assert not sandbox[1]


@pytest.mark.parametrize(
    ("action", "method"),
    [("builds", "GetAppBuilds"), ("branches", "GetAppBetas"), ("depots", "GetAppDepotVersions")],
)
def test_publisher_read(tmp_path, server, action, method, caplog):
    pending, requests = server
    pending.append(
        httpx.Response(
            200,
            headers={"X-Private-Test": "1"},
            json={"response": {"result": 1, "items": [{"buildid": 65, "password": "omit-me"}]}},
        )
    )
    output = partner.run(tmp_path, {**APP, "api_url": "https://example.invalid"}, action, count=3)
    (request,) = requests
    assert request.method == "GET"
    assert request.url.host == "partner.steam-api.com"
    assert request.url.path == f"/ISteamApps/{method}/v1/"
    assert request.headers["x-webapi-key"] == SECRET
    assert request.url.params["appid"] == "123"
    if action == "builds":
        assert request.url.params["count"] == "3"
    assert "omit-me" not in json.dumps(output)
    assert SECRET not in str(request.url) + caplog.text + json.dumps(output)
    assert output["response"]["items"] == [{"buildid": 65}]


@pytest.mark.parametrize(
    "branch",
    ["", "public", "PUBLIC", "defAULT", "public ", "public\n", "public\x00", "-", "☁", "qa%00"],
)
def test_never_default(tmp_path, server, branch):
    with pytest.raises(ValueError, match="测试分支"):
        partner.run(
            tmp_path,
            {"app_id": 123},
            "promote",
            branch=branch,
            build_id=45,
            confirm=f"PROMOTE 123 45 {branch}",
        )
    assert not server[1]


def test_preview_and_confirmation_binding(tmp_path, sandbox):
    expected = partner.run(tmp_path, APP, "promote", build_id=45)
    assert expected["dry_run"] and expected["confirmation"] == "PROMOTE 123 45 qa"
    for cfg, build, branch in [
        ({**APP, "app_id": 124}, 45, "qa"),
        (APP, 46, "qa"),
        (APP, 45, "test"),
    ]:
        with pytest.raises(ValueError, match="确认短语"):
            partner.run(
                tmp_path,
                cfg,
                "promote",
                build_id=build,
                branch=branch,
                confirm=expected["confirmation"],
            )
    with pytest.raises(ValueError, match="安全服务端"):
        partner.run(tmp_path, APP, "promote", build_id=45, confirm=expected["confirmation"])
    assert not sandbox[1]


@pytest.mark.parametrize(("status", "expected"), [(200, "accepted"), (201, "pending_confirmation")])
def test_staging_only_mock(tmp_path, server, status, expected):
    pending, requests = server
    pending.append(httpx.Response(status, json={"response": {"result": 1}}))
    output = partner.run(tmp_path, APP, "promote", build_id=45, confirm="PROMOTE 123 45 qa")
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == "https://partner.steam-api.com/ISteamApps/SetAppBuildLive/v2/"
    assert request.headers["x-webapi-key"] == SECRET
    assert parse_qs(request.content.decode()) == {
        "appid": ["123"],
        "buildid": ["45"],
        "betakey": ["qa"],
    }
    assert output["status"] == expected and not output["dry_run"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(307, headers={"location": "https://example.invalid/?echo=" + SECRET}),
        httpx.Response(429, text=SECRET),
        httpx.Response(200, json={"response": {"message": SECRET, "result": 1}}),
        httpx.Response(200, json={"response": {"result": 2}}),
        httpx.Response(200, json={"response": {}}),
        httpx.Response(200, text="not json" + SECRET),
    ],
)
def test_no_retry_or_credential_echo(tmp_path, server, response, caplog):
    pending, requests = server
    pending.append(response)
    with pytest.raises(ValueError) as error:
        partner.run(tmp_path, APP, "promote", build_id=45, confirm="PROMOTE 123 45 qa")
    assert len(requests) == 1
    assert SECRET not in str(error.value) + caplog.text


def test_public_review_aggregation(tmp_path, server):
    pending, requests = server
    pending.append(
        httpx.Response(
            200,
            json={
                "response": {
                    "query_summary": {"total_reviews": 999},
                    "reviews": [
                        {
                            "recommendationid": "77",
                            "language": "schinese",
                            "voted_up": False,
                            "review": "存档卡死",
                            "author": {"steamid": "hidden"},
                        },
                        {
                            "recommendationid": "78",
                            "language": "english",
                            "voted_up": False,
                            "review": "crash",
                        },
                        {
                            "recommendationid": "79",
                            "language": "english",
                            "voted_up": True,
                            "review": "no crash",
                        },
                    ],
                }
            },
        )
    )
    data = partner.run(tmp_path, APP, "reviews", count=3)
    (request,) = requests
    assert "x-webapi-key" not in request.headers
    assert request.url.path == "/IUserReviewsService/GetAppReviews/v1/"
    assert json.loads(request.url.params["input_json"]) == {
        "appid": 123,
        "languages": ["all"],
        "filter": 1,
        "purchase_type": 1,
        "num_per_page": 3,
    }
    assert data["sample_size"] == 3 and data["positive_pct"] == 33.3
    assert data["negative_topics"][0]["example_ids"] == ["77", "78"]
    assert data["steam_query_summary"]["total_reviews"] == 999
    assert "hidden" not in str(data)
    pending.append(httpx.Response(200, json={"response": {"query_summary": {"num_reviews": 0}}}))
    assert partner.run(tmp_path, APP, "reviews")["positive_pct"] is None


def test_store(tmp_path, server):
    pending, requests = server
    pending.append(
        httpx.Response(
            200,
            json={
                "123": {
                    "success": True,
                    "data": {
                        "name": "Sky",
                        "supported_languages": "English<strong>*</strong>",
                        "screenshots": [{}],
                    },
                }
            },
        )
    )
    result = partner.run(tmp_path, APP, "store", country="gb")
    assert result["country"] == "GB" and result["media_counts"] == {
        "screenshots": 1,
        "movies": None,
    }
    assert result["supported_languages"] == "English*"
    assert "x-webapi-key" not in requests[0].headers
    pending.append(httpx.Response(200, json={"123": {"success": False}}))
    with pytest.raises(ValueError):
        partner.run(tmp_path, APP, "store")


def test_sales_aggregation(tmp_path):
    name = "export.csv"
    (tmp_path / name).write_text(
        "Sales report\nDate,App ID,Net Units Sold,Gross Steam Sales (USD),Unnecessary\n"
        '2026-03-01,123,2,"$1,200.10",X\n03/01/2026,123,-1,($9.90),Y\n'
        "2026-03-03,123,5,200.0123,Z\n2026-03-02,999,12,200,ZZ\nTotal,,18,0,\n",
        encoding="utf-8-sig",
    )
    result = partner.run(tmp_path, APP, "sales", file=name)
    assert result["app_id_checked"] and result["ignored_other_apps"] == 1
    assert result["totals"] == {"net_units": 6, "gross_usd": 1390.2123}
    assert result["missing_days"] == 1 and result["comparison"] is None
    assert result["latest_days"][0]["net_units"] == 1


@pytest.mark.parametrize(
    "contents",
    [
        "Date,Balance\n2026-01-01,100",
        "Date,Adds,Additions\n2026-01-01,1,2",
        "Date,Adds\n2026-01-01,1,2",
        "Date,Adds\n2026-02-30,2",
        "Date,Adds\n2026-01-01,=no",
        "Date,Adds\n2026-01-01,1.5",
        "Date,Adds\n2026-01-01,",
    ],
)
def test_invalid_reports_do_not_produce_partial_totals(tmp_path, contents):
    (tmp_path / "wishlist.csv").write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError):
        partner.run(tmp_path, APP, "wishlists", file="wishlist.csv")


def test_wishlist_trends_and_boundary(tmp_path):
    p = tmp_path / "wishlist.tsv"
    text = "DateLocal\tWishlist_Adds\tWishlist_Deletes\tBalance\n"
    text += "".join(f"2026-01-{n:02d}\t{n}\t0\t999\n" for n in range(1, 15))
    p.write_text(text, encoding="utf-8")
    result = partner.run(tmp_path, APP, "wishlists", file=p.name)
    assert result["totals"] == {"adds": 105, "deletes": 0}
    assert result["comparison"]["change_pct"] == {"adds": 175.0, "deletes": None}
    with pytest.raises(ValueError):
        partner.run(tmp_path, APP, "wishlists", file="../wishlist.tsv")
    with pytest.raises(ValueError):
        partner.run(tmp_path, APP, "sales", file="private.json")


def test_planning_and_announcement(tmp_path):
    demo = {**APP, "title": "Sky", "kind": "demo", "release_date": "2028-03-01"}
    plan = partner.run(tmp_path, demo, "plan")
    assert plan["timeline"][0]["date"] == "2028-01-26"
    assert all(x["date"] is None for x in partner.run(tmp_path, APP, "plan")["timeline"])
    result = partner.run(
        tmp_path, demo, "announcement", language="english", version="0.2", changes=["Faster menus"]
    )
    assert result["draft"] and "Demo" in result["title"] and "- Faster menus" in result["text"]
    assert not list(tmp_path.iterdir())


def test_sample_is_offline(server):
    root = Path(__file__).resolve().parents[1] / "examples" / "demo"
    cfg = project.read(root)
    assert cfg["sample"] is True
    assert partner.run(root, cfg, "sales")["totals"]["net_units"] == 246
    assert partner.run(root, cfg, "wishlists")["comparison"]["latest_7"]["adds"] == 221
    for action in ["reviews", "store", "builds", "branches", "depots", "promote"]:
        with pytest.raises(ValueError, match="样例"):
            partner.run(root, cfg, action, build_id=45, confirm="PROMOTE 999901 45 qa")
    assert not server[1]


def test_spacewar_never_promotes(tmp_path, server):
    cfg = {**APP, "app_id": 480}
    preview = partner.run(tmp_path, cfg, "promote", build_id=3)
    assert preview["dry_run"]
    with pytest.raises(ValueError, match="480"):
        partner.run(tmp_path, cfg, "promote", build_id=3, confirm=preview["confirmation"])
    assert not server[1]
