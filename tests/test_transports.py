"""Offline end-to-end tests against real CLI and MCP stdio child processes."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import shutil
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

REPO = Path(__file__).resolve().parents[1]
DEMO = REPO / "examples" / "demo"
CONFIG = "steam-pilot.json"


@pytest.fixture
def demo(tmp_path):
    return shutil.copytree(
        DEMO, tmp_path / "云海 demo", ignore=shutil.ignore_patterns(".steampilot")
    )


def _env():
    keep = {
        "PATH",
        "HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "USERPROFILE",
        "SYSTEMROOT",
        "WINDIR",
        "APPDATA",
        "LOCALAPPDATA",
        "COMSPEC",
        "PATHEXT",
    }
    return {
        **{k: v for k, v in os.environ.items() if k.upper() in keep},
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(REPO / "src"),
    }


def _cli(project, *args, status=0):
    p = subprocess.run(
        [sys.executable, "-m", "steampilot", "--project", str(project), *args],
        cwd=REPO,
        env=_env(),
        capture_output=True,
        encoding="utf-8",
        timeout=40,
        check=False,
    )
    assert p.returncode == status, (p.stdout, p.stderr)
    return json.loads(p.stderr if status == 2 else p.stdout)


def test_cli_init_does_not_overwrite(tmp_path):
    assert not _cli(tmp_path, "doctor")["project"]
    result = _cli(tmp_path, "init", "--title", "测试项目")
    assert result["path"] == CONFIG
    assert _cli(tmp_path, "doctor")["project"]
    assert _cli(tmp_path, "workspace")["config"]["title"] == "测试项目"
    old = (tmp_path / CONFIG).read_bytes()
    assert "error" in _cli(tmp_path, "init", "--title", "Overwritten", status=2)
    assert (tmp_path / CONFIG).read_bytes() == old
    assert not _cli(tmp_path, "check", status=1)["ok"]


def test_cli_fix_demo_manifest_and_report(demo):
    before = _cli(demo, "pipe", "manifest", status=1)
    assert any(issue["code"] == "pipe.demo_forbidden" for issue in before["issues"])
    assert not (demo / ".steampilot" / "build" / "manifest.json").exists()
    project = _cli(demo, "workspace")
    project["config"]["build"]["depots"][0]["exclude"] = ["Full/*"]
    candidate = demo / "candidate.json"
    candidate.write_text(json.dumps(project["config"], ensure_ascii=False), encoding="utf-8")
    proposal = _cli(demo, "preview-config", "--config", candidate.name)
    assert proposal["base"] == project["revision"]
    saved = _cli(demo, "save", "--config", candidate.name, "--base", proposal["base"])
    assert saved["changed"] and (demo / saved["backup"]).is_file()
    after = _cli(demo, "pipe", "manifest")
    assert after["ok"] and after["file_count"] == 2
    manifest = json.loads((demo / after["path"]).read_text(encoding="utf-8"))
    depot = manifest["depots"][0]
    assert depot["excluded"] == ["Full/storm.txt"]
    assert {f["path"] for f in depot["files"]} == {"Routes/harbor.txt", "SkyParcel.bin"}
    assert (demo / "payload" / "windows" / "Full" / "storm.txt").is_file()
    report = _cli(demo, "report")
    assert all((demo / file).is_file() for file in report["paths"])
    record = json.loads((demo / ".steampilot/reports/review.json").read_text(encoding="utf-8"))
    assert not record["ok"]  # Fixing a depot cannot fix missing store assets.
    assert "pipe.demo_forbidden" not in {x["code"] for x in record["issues"]}
    assert "store.screenshots" in {x["code"] for x in record["issues"]}


def test_cli_local_reports_and_translation_proposal(demo):
    assert _cli(demo, "partner", "sales")["totals"]["net_units"] == 246
    assert _cli(demo, "partner", "wishlists")["totals"]["adds"] == 496
    before = (demo / CONFIG).read_bytes()
    sheet = _cli(demo, "store", "export")
    path = demo / sheet["path"]
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    key = "achievement.FIRST_STAMP.description"
    next(r for r in rows if r["key"] == key)["target"] = "Deliver three letters."
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    result = _cli(demo, "store", "import", "--path", sheet["path"])
    assert result["updated"] == 1 and "Deliver three letters." in result["proposal"]["diff"]
    assert (demo / CONFIG).read_bytes() == before


@asynccontextmanager
async def _session(root, *args):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "steampilot", "--project", str(root), "serve", *args],
        env=_env(),
        cwd=REPO,
    )
    async with (
        asyncio.timeout(60),
        stdio_client(server) as streams,
        ClientSession(*streams) as session,
    ):
        greeting = await session.initialize()
        assert greeting.serverInfo.name == "SteamPilot"
        yield session


async def _call(session, tool_name, **arguments):
    result = await session.call_tool("pilot_" + tool_name, arguments)
    assert not result.isError, result.content
    assert isinstance(result.structuredContent, dict)
    return result.structuredContent


def test_stdio_readonly_schema_prompts_and_resources(demo):
    before = (demo / CONFIG).read_bytes()

    async def exercise():
        async with _session(demo, "--readonly") as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert {"pilot_check", "pilot_store_translations", "pilot_workspace"} <= tools.keys()
            assert not {
                "pilot_save",
                "pilot_report",
                "pilot_handoff",
                "pilot_store_export",
                "pilot_store_resize",
                "pilot_pipe_manifest",
                "pilot_pipe_preview",
                "pilot_pipe_upload",
                "pilot_partner_promote",
                "pilot_partner_builds",
                "pilot_partner_reviews",
                "pilot_partner_store",
            }.intersection(tools)
            assert all(
                t.annotations.readOnlyHint and not t.annotations.openWorldHint
                for t in tools.values()
            )
            schema = tools["pilot_store_translations"].inputSchema["properties"]
            assert "integer" in json.dumps(schema["limit"]) and "string" in json.dumps(
                schema["language"]
            )
            assert tools["pilot_store_translations"].outputSchema["type"] == "object"
            resources = {str(r.uri) for r in (await client.list_resources()).resources}
            uri = "steampilot://store/specs"
            assert {uri, "steampilot://release/checklist"} <= resources
            specs = await client.read_resource(AnyUrl(uri))
            assert json.loads(specs.contents[0].text)["assets"]["header"]["size"] == [920, 430]
            prompts = {p.name for p in (await client.list_prompts()).prompts}
            assert {"release_review", "store_copy", "localize"} <= prompts
            prompt = await client.get_prompt("localize", {"language": "english"})
            assert "english" in prompt.messages[0].content.text
            tasks = await _call(client, "store_translations", language="english", limit=1)
            assert (
                tasks["total"] == 1
                and tasks["tasks"][0]["key"] == "achievement.FIRST_STAMP.description"
            )
            check = await _call(client, "check")
            assert not check["ok"] and any(
                i["code"] == "pipe.demo_forbidden" for i in check["issues"]
            )
            assert (await client.call_tool("pilot_report", {})).isError

    asyncio.run(exercise())
    assert (demo / CONFIG).read_bytes() == before
    assert not (demo / ".steampilot").exists()


def test_stdio_local_save_history_and_optimistic_lock(demo):
    async def exercise():
        async with _session(demo) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert not {
                "pilot_pipe_upload",
                "pilot_pipe_preview",
                "pilot_partner_promote",
                "pilot_partner_branches",
                "pilot_partner_store",
                "pilot_partner_depots",
            }.intersection(tools)
            assert set(tools["pilot_save"].inputSchema["required"]) == {"base", "config"}
            assert tools["pilot_save"].annotations.destructiveHint
            original = await _call(client, "workspace")
            config = original["config"]
            old_notes = config["notes"]
            config["notes"] = "Edited using local tools."
            plan = await _call(client, "preview_config", config=config)
            assert plan["base"] == original["revision"]
            assert "Edited using local tools." in plan["diff"]
            saved = await _call(client, "save", config=config, base=original["revision"])
            assert saved["changed"] and saved["revision"] != original["revision"]
            history = await _call(client, "history")
            backup = Path(saved["backup"]).name
            assert backup in history["snapshots"]
            previous = await _call(client, "restore_preview", name=backup)
            assert previous["config"]["notes"] == old_notes
            config["notes"] = "Stale edit"
            stale = await client.call_tool(
                "pilot_save", {"config": config, "base": original["revision"]}
            )
            assert stale.isError
            assert (await _call(client, "workspace"))["config"][
                "notes"
            ] == "Edited using local tools."

    asyncio.run(exercise())
