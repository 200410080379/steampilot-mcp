"""Fresh agent sessions and read-only capability boundaries."""

import asyncio
import io
import sys
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from steampilot import project
from steampilot.agent import Agent, Product
from steampilot.common import CONFIG, pretty
from steampilot.mcp_server import make_server
from steampilot.service import Workspace


def test_agent_modes_have_no_frontend_or_direct_form_tools(tmp_path):
    async def verify():
        for readonly in (True, False):
            server = make_server(Workspace(tmp_path, readonly=readonly))
            tools = {t.name: t for t in await server.list_tools()}
            assert {
                "pilot_begin",
                "pilot_edit_copy",
                "pilot_prepare_project",
                "pilot_plan_details",
                "pilot_discover",
                "pilot_release_brief",
            } <= tools.keys()
            assert (
                not {
                    "pilot_store_connect",
                    "pilot_store_apply",
                    "pilot_studio_export",
                    "pilot_studio_receipt",
                    "pilot_execute_branch",
                    "pilot_create_leaderboard",
                }
                & tools.keys()
            )
            assert ("pilot_commit" in tools) != readonly
            assert all("confirm" not in tool.inputSchema["properties"] for tool in tools.values())
            if readonly:
                assert all(t.annotations.readOnlyHint for t in tools.values())
            assert {"Changes", "Edit", "Achievement"} <= tools["pilot_edit_copy"].inputSchema[
                "$defs"
            ].keys()

    asyncio.run(verify())
    assert "steampilot.web" not in sys.modules


def test_proposal_without_files_in_readonly(tmp_path):
    async def verify():
        async with create_connected_server_and_client_session(
            make_server(Workspace(tmp_path, readonly=True))
        ) as c:
            response = await c.call_tool(
                "pilot_prepare_project", {"details": {"title": "Game", "primary": "english"}}
            )
            assert response.structuredContent["next"] == "readonly"
            plan_id = response.structuredContent["plan_id"]
            assert (await c.call_tool("pilot_commit", {"plan_id": plan_id})).isError
            assert (await c.call_tool("pilot_discard", {"plan_id": plan_id})).structuredContent[
                "status"
            ] == "discarded"

    asyncio.run(verify())
    assert not list(tmp_path.iterdir())


def test_agent_no_hardlink_volume(tmp_path, monkeypatch):
    def denied(*args):
        raise PermissionError(1, "operation not permitted")

    monkeypatch.setattr(Path, "hardlink_to", denied)
    session = Agent(Workspace(tmp_path))
    plan = session.prepare(Product(title="New"), False, None)
    assert session.commit(plan["plan_id"])["ok"]
    assert project.read(tmp_path)["title"] == "New"


def test_get_field_and_art_only_by_configured_slot(tmp_path):
    from base64 import b64decode

    img = tmp_path / "card.png"
    Image.new("RGB", (1200, 320), (10, 15, 30)).save(img)
    original = img.read_bytes()
    (tmp_path / CONFIG).write_text(
        pretty(
            {
                "title": "Game",
                "store": {
                    "assets": {"header": "card.png"},
                    "texts": {"schinese": {"short": "待发售的游戏"}},
                    "screenshots": ["card.png"],
                },
            }
        ),
        encoding="utf8",
    )

    async def verify():
        async with create_connected_server_and_client_session(
            make_server(Workspace(tmp_path, readonly=True))
        ) as c:
            field = await c.call_tool(
                "pilot_read_field", {"language": "schinese", "key": "short", "limit": 2}
            )
            assert (
                field.structuredContent["text"] == "待发"
                and field.structuredContent["next_offset"] == 2
            )
            for args in [{"slot": "header"}, {"slot": "screenshot", "screenshot_index": 1}]:
                art = await c.call_tool("pilot_view_art", args)
                assert not art.isError
                data = art.content[0]
                assert data.type == "image" and data.mimeType == "image/png"
                with Image.open(io.BytesIO(b64decode(data.data))) as result:
                    assert result.width == 1152
            for args in [
                {"slot": "../card.png"},
                {"slot": "screenshot", "screenshot_index": 0},
                {"slot": "icon"},
            ]:
                assert (await c.call_tool("pilot_view_art", args)).isError

    asyncio.run(verify())
    assert img.read_bytes() == original


@pytest.mark.parametrize("other", ["control", "partner-read", "builder"])
def test_store_mode_separation(tmp_path, other):
    from steampilot.cli import execute, parser

    args = parser().parse_args(
        ["--project", str(tmp_path), "serve", "--store-backend", "--" + other]
    )
    with pytest.raises(ValueError, match="不可与"):
        execute(args)
