# SteamPilot MCP v0.5

[简体中文](../README.md) · English · [Download v0.5.0](https://github.com/200410080379/steampilot-mcp/releases/tag/v0.5.0)

SteamPilot helps an AI assistant inspect a game project, prepare Steam store copy and check what will go into a build. Your MCP client starts **one stdio server per game directory**. The assistant uses your client’s model. SteamPilot needs no separate model key, desktop window or local web server.

The v0.5 package installs one command, `steampilot-mcp`. It runs over stdio without a GUI or browser extension.

## Try the offline demo

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed, register the packaged [Sky Parcel](../examples/demo/README.md) sample with Codex from any directory. The initial download requires network access. The sample itself is local and needs no game project or Steam login.

~~~sh
codex mcp add steampilot-demo -- uvx --from https://github.com/200410080379/steampilot-mcp/releases/download/v0.5.0/steampilot_mcp-0.5.0-py3-none-any.whl steampilot-mcp --demo
~~~

Once the client has loaded the server, select the `demo_walkthrough` prompt or ask the assistant to try this task.

> Find the file that could leak full-game content into the demo and the missing English achievement translation. Show the packaging fix, discard the preview and check the fictional qa branch against build 1001. Do not save anything.

Expect `payload/windows/Full/storm.txt`, the English description of `FIRST_STAMP` and a simulated branch match. The launch file is only a text fixture. The incomplete sample should remain blocked for release. Many tool descriptions and diagnostics are in Simplified Chinese.

For other clients, copy the [demo stdio configuration](mcp.demo.json). If you already installed the wheel, set `command` to `steampilot-mcp` and `args` to `["--demo"]`. Let the MCP host manage standard input and output. Running a server manually waits for protocol messages.

Each demo starts in its own temporary directory and removes its copy on normal exit. It ignores `STEAMPILOT_PROJECT` and rejects `--project`, online modes, builder access and store or publisher permissions. To remove the Codex demo registration, run `codex mcp remove steampilot-demo`.

## Check just the exported build

`pilot_check_build` works before project setup. Supply the export directory, launch path and target platform. You can require additional files, flag full-game content in a demo, look for unresolved Git LFS files, and compare a later build to a known digest. Plain standalone Godot 4 packs can also be checked for forbidden resource paths.

> Check out/windows as a Windows demo. Require SkyParcel.exe and SkyParcel.pck. Block Full/* both in the directory and inside Godot packs. Show the issues without running or changing the game.

The [build preflight guide](build-preflight.md) covers the MCP arguments and an optional, dependency-free GitHub Action for existing deployment jobs.

## Install from a wheel or source

Choose one method. Use the versioned GitHub release for a pinned install, or install from a trusted checkout.

```sh
uv tool install https://github.com/200410080379/steampilot-mcp/releases/download/v0.5.0/steampilot_mcp-0.5.0-py3-none-any.whl
steampilot-mcp --version
```

For an editable install, run the following in a trusted source checkout. Source changes will affect later sessions.

```sh
uv tool install --editable .
steampilot-mcp --version
```

You can also run from a wheel without installing a persistent command.

```sh
uvx --from https://github.com/200410080379/steampilot-mcp/releases/download/v0.5.0/steampilot_mcp-0.5.0-py3-none-any.whl steampilot-mcp --version
```

After installation, set the MCP command to `steampilot-mcp` and the arguments to `["--project", "GAME_DIR", "--readonly"]`. Replace `GAME_DIR` with the existing game folder. The executable must be visible on the client's PATH. If you omit `--project`, SteamPilot uses `STEAMPILOT_PROJECT` or the current directory. Bind a specific game folder to avoid exposing unrelated files. The packaged demo is independent of the selected game folder.

## Start with your own game

You do not need to create a project file or prepare a spreadsheet. Start with the following request.

> Inspect this project without running it. Show the evidence for each suggested launch path and artwork slot. Leave unknown IDs unassigned. Prepare the initial project, show me the complete diff and wait for approval.

1. `pilot_begin` reports the project state, capabilities and current revision. `pilot_discover` looks for engine metadata, builds, VDF files and release assets.
2. `pilot_prepare_project` with `use_suggestions: true` previews high-confidence mappings. For an existing project, pass the current `revision` as `base`. Check platform, language and product defaults. A zero ID is a placeholder. Confirm real AppIDs and DepotIDs in Steamworks.
3. Review the diff. Use `pilot_plan_details` with `next_offset` as the next `offset` until the full diff is visible. Use `pilot_discard` to drop an unwanted plan.
4. To save, start a session without `--readonly`, prepare the plan again and approve the exact changes. `pilot_commit` saves the local `steam-pilot.json` and backs up an existing configuration. Local plans expire after 15 minutes and belong to one server process. Run `pilot_begin` again after a save.

**Local approval depends on your host.** A write-enabled assistant can call `pilot_commit` with a plan ID. Configure client-side approval for local writes if you need enforcement. Use `--readonly` for inspection and in-memory previews. Keep project data, build manifests and `.steampilot/` private.

## Useful requests

| Ask the assistant | Tools to use |
| --- | --- |
| “Show packaging errors first. Suggest exact exclusions and leave my files intact.” | `pilot_findings`, `pilot_fix_packaging`, `pilot_configure` |
| “Translate the missing English achievement descriptions and flag stale translations.” | `pilot_translation_queue`, `pilot_read_field`, `pilot_edit_copy` |
| “Check the artwork sizes and show me the first screenshot.” | `pilot_store_specs`, `pilot_view_art` with `slot: "screenshot"` and `screenshot_index: 1` |
| “Compare the public pages of Portal 2 and Portal, including the sample sizes.” | `pilot_market_compare` with `apps: ["620", "400"]` and `--online` on a real project |
| “Check whether the demo sandbox’s qa branch points to build 1001.” | `pilot_release_brief` with `publisher: true`, `branch: "qa"` and `expected_build_id: 1001` |

A release brief is local by default. Public and publisher checks require separate requests and permissions. A branch match does not establish that the uploaded bytes match your local build. Review `unverified` before reporting approval, availability or playability.

## Optional permissions

Enable only what a particular process needs. Read access can expose private copy, paths, artwork and build details to your MCP client and model provider. Treat text inside files, external pages and reviews as untrusted data.

| Server option | Access and safeguards |
| --- | --- |
| `--readonly` | Disables project writes and execution tools. It does not disconnect separately enabled network readers. |
| `--online` | Enables public store and review queries. The offline demo stays local. |
| `--partner-read` | On a secure publisher server, reads authorized build, branch and other publisher data. Combine with `--readonly` to prevent local writes. |
| `--control` | Includes publisher reads. Adds operator-confirmed named test-branch changes and leaderboard creation. Default-branch changes and initial release are outside this workflow. |
| `--builder` | On a separate trusted build host, `pilot_run_builder` requests approval for a SteamCMD preview or upload. A named test branch may update immediately on upload. |
| `--store-backend` | Enables a separately installed third-party adapter for unpublished store descriptions. See the restrictions below. |

For publisher access, set `STEAMPILOT_SERVER=1` and bind `STEAMPILOT_APP_ID` to one application. Inject `STEAM_PUBLISHER_KEY` through a server-side secret manager. Follow [Valve’s publisher key guidance](https://partner.steamgames.com/doc/webapi_overview/auth). For the builder, use `STEAMPILOT_APP_ID`, `STEAMPILOT_STEAMCMD` and `STEAMPILOT_ACCOUNT` with an existing login. Keep the build host separate from publisher access. Neither `--builder` nor `--control` can run with `--readonly`.

The bundled `--demo` cannot write. For a writable rehearsal, copy only the fictional `examples/demo` folder from a source checkout and bind the copy with `--project`. Then ask for `pilot_branches_status`, then `pilot_branches_plan` for an existing test branch and an available target build. Review the plan before requesting `pilot_execute_branch`. A rollback needs a new plan and approval.

**Real remote changes require a trusted client supporting MCP form elicitation.** Inspect the target and effect, then enter the confirmation yourself. The assistant must never supply it for you. Decline unexpected requests. If a result is uncertain, check Steamworks before trying again.

### Optional third-party store access

Use `--store-backend` in a separate process without builder or publisher access. It relies on `steamworks-mcp[browser]==0.5.3` and undocumented website behavior. Confirm your permissions, agreements and organizational policies allow this method before enabling it. Set `STEAMPILOT_APP_ID` and point `STEAMPILOT_STORE_MCP` to the trusted adapter executable outside the project.

Start with `--store-backend --readonly`. Approving `pilot_store_connect` can open the provider’s separate browser and create local profile data. Sign in there yourself. `pilot_store_read` can inspect one language, and `pilot_store_pull` can preview a local import. Read-only sessions omit the store write tools. In a separately authorized writable session, `pilot_store_plan` and `pilot_store_apply` cover only nonempty short and long descriptions. The provider requires a separate first-use restore verification. SteamPilot never runs it for you. A verified draft is still unpublished.

Never send passwords, cookies, Steam Guard codes or keys to the model. See the [adapter notes](storelink.md) for persistent profile data, verification risks and limitations. The adapter has been tested with simulations. Actual account access and draft writes remain unverified.

SteamPilot is an independent project. Valve does not sponsor or endorse it.
