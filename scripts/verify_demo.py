"""Exercise the public --demo entry point from an unrelated working directory."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

import steampilot


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


async def verify(command: str, prefix: list[str]) -> dict:
    with TemporaryDirectory(prefix="steampilot-client-") as tmp:
        root = Path(tmp).resolve()
        caller = root / "unrelated project"
        caller.mkdir()
        sentinel = caller / "steam-pilot.json"
        sentinel.write_bytes(b"must not be used")
        storage = root / "scratch"
        storage.mkdir()
        server = StdioServerParameters(
            command=command,
            args=[*prefix, "--demo"],
            cwd=caller,
            env={
                "STEAMPILOT_PROJECT": str(caller),
                "PYTHONUTF8": "1",
                "TMP": str(storage),
                "TEMP": str(storage),
                "TMPDIR": str(storage),
            },
        )
        async with (
            asyncio.timeout(60),
            stdio_client(server) as streams,
            ClientSession(*streams) as client,
        ):
            await client.initialize()
            tools = (await client.list_tools()).tools
            require(
                all(t.annotations.readOnlyHint and not t.annotations.openWorldHint for t in tools),
                "unexpected write or network tool",
            )
            require("pilot_commit" not in {t.name for t in tools}, "commit available in demo")
            instructions = await client.get_prompt("demo_walkthrough")
            require("pilot_begin" in instructions.messages[0].content.text, "missing walkthrough")
            for name, params in [("localize", {"language": "english"}), ("onboard_game", {})]:
                prompt = await client.get_prompt(name, params)
                require(
                    "pilot_commit" not in prompt.messages[0].content.text,
                    "write instruction in demo",
                )
            workflow = await client.read_resource(AnyUrl("steampilot://agent/workflow"))
            require(
                "pilot_commit" not in workflow.contents[0].text, "write instruction in workflow"
            )

            async def tool(name, **args):
                result = await client.call_tool(name, args)
                require(not result.isError and isinstance(result.structuredContent, dict), name)
                return result.structuredContent

            start = await tool("pilot_begin")
            require(
                start["state"] == "sample" and not any(start["capabilities"].values()),
                "incorrect scope",
            )
            found = await tool("pilot_findings", area="pipe", level="error")
            require(
                [row["code"] for row in found["issues"]] == ["pipe.demo_forbidden"],
                "packaging check",
            )
            translations = await tool("pilot_translation_queue", language="english")
            missing = [t["key"] for t in translations["tasks"] if t["status"] == "missing"]
            require(missing == ["achievement.FIRST_STAMP.description"], "missing translation")
            plan = await tool("pilot_fix_packaging", base=start["revision"])
            require(
                plan["excluded"] == ["payload/windows/Full/storm.txt"]
                and plan["next"] == "readonly",
                "unexpected preview",
            )
            diff = await tool("pilot_plan_details", plan_id=plan["plan_id"])
            require(
                "Full/storm.txt" in diff["diff"] and diff["next_offset"] is None, "incomplete diff"
            )
            await tool("pilot_discard", plan_id=plan["plan_id"])
            brief = await tool(
                "pilot_release_brief", publisher=True, branch="qa", expected_build_id=1001
            )
            require(
                brief["mode"] == "sample"
                and brief["publisher"]["mode"] == "sample"
                and brief["publisher"]["branch_status"] == "match"
                and brief["grade"] == "blocked",
                "incorrect simulated branch or release result",
            )
            end = await tool("pilot_begin")
            require(
                end["revision"] == start["revision"] and not end["pending_plans"], "sample changed"
            )
        require(
            list(caller.iterdir()) == [sentinel] and sentinel.read_bytes() == b"must not be used",
            "caller directory changed",
        )
        require(not list(storage.glob("steampilot-sample-*")), "sample was not cleaned up")
        return {
            "version": start["version"],
            "mode": start["state"],
            "read_only": True,
            "transport": "stdio",
            "forbidden_files": 1,
            "missing_translations": 1,
            "simulated_qa": 1001,
            "preview_discarded": True,
            "caller_unchanged": True,
            "steam": "not_requested",
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-wheel", action="store_true")
    opts = parser.parse_args()
    if opts.require_wheel:
        package = Path(steampilot.__file__).parent
        require((package / "_demo" / "steam-pilot.json").is_file(), "wheel fixtures missing")
    exe = Path(sys.executable).with_name(
        "steampilot-mcp.exe" if os.name == "nt" else "steampilot-mcp"
    )
    require(exe.is_file(), "Install SteamPilot in the test environment first.")
    print(json.dumps(asyncio.run(verify(str(exe), []))))


if __name__ == "__main__":
    main()
