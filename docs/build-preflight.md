# Build preflight without a Steam account

[简体中文](steampipe.md) · [Agent setup](agent.en.md) · [Working CI example](../.github/workflows/test.yml)

Check an **exported game directory** before handing it to your deployment job. The MCP tool and the GitHub Action share the same read-only SteamPipe inventory rules. Neither needs an AppID, DepotID, project configuration, Steam credentials or a running game.

## Check a build from an MCP client

Bind SteamPilot to a specific project. For example, with `--project /games/SkyParcel`, the following call checks `/games/SkyParcel/out/windows`. Run `pilot_check_build` with these arguments.

```json
{
  "directory": "out/windows",
  "platform": "windows",
  "launch": "SkyParcel.exe",
  "required": ["SkyParcel.pck"],
  "forbidden": ["Full/*", "*.psd"],
  "godot_forbidden": ["res://Full/*"],
  "fingerprint": true
}
```

Remove `godot_forbidden` for builds without standalone Godot packs. The local MCP response can contain private relative paths. It returns up to 20 findings per call. Continue with the same inputs and `offset` set to `next_offset` while it is present. The checks never create a SteamPilot configuration or stage files.

Try it on the [fictional demo](../examples/demo/README.md) by using `directory: payload/windows`, `launch: SkyParcel.bin`, `platform: windows` and `forbidden: ["Full/*"]`. The expected blocker is `pipe.demo_forbidden`. The demo has loose files only.

## Put a check before a Steam upload

After your own build or artifact download step, run the check on the exact directory that will ship. The composite action uses Bash and Python 3.11+ in isolated, standard-library-only mode. It does not install packages or invoke a build, third-party action or SteamCMD. A trusted Python executable must be on PATH.

```yaml
- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1
  with:
    python-version: "3.13"
- name: Check Windows demo
  id: check
  uses: 200410080379/steampilot-mcp@v0.4.0
  with:
    directory: out/windows
    platform: windows
    launch: SkyParcel.exe
    required: |
      SkyParcel.pck
    forbidden: |
      Full/*
      *.psd
    godot-forbidden: |
      res://Full/*
    fail-on: error
    fingerprint: "true"
```

Pin the action to a reviewed commit for production. Run the check with read-only repository permissions and without Steam secrets. Keep a privileged upload job separate from untrusted pull requests. The action prints fixed diagnostic codes, counts and general suggestions. GitHub can display the workflow and its input strings, so keep confidential names and patterns out of public workflow inputs.

| Input | What to pass |
|---|---|
| `directory` | A dedicated subdirectory below the workspace. Absolute paths, parent segments and links are rejected. |
| `platform` | `windows`, `linux` or `macos`. Use a separate step per exported platform. |
| `launch` | Exact path relative to the installation root. For macOS you can pass `Game.app`. A present Info.plist must name a real entry point. Verify signing and launch separately. |
| `required` | Optional nonempty files with exact spelling, one per line. For Unity try `UnityPlayer.dll` and `Game_Data/globalgamemanagers`. For Unreal check your actual cooked output paths. |
| `forbidden` | Optional loose-file patterns, one per line. A matching file blocks the check. This never edits the build or applies upload exclusions. |
| `godot-forbidden` | Optional resource path patterns inside standalone Godot 4 PCK files. See below. |
| `fail-on` | `error` by default. `warning` also blocks warnings. `never` records findings without failing the step. Invalid inputs or a failed directory scan always fail. |
| `fingerprint` | `"true"` streams all eligible files to produce a payload digest when no blockers are found. Default `"false"`. |
| `expected-digest` | A previous payload digest. Supplying one enables hashing and reports `pipe.payload_changed` on a mismatch. |

Patterns are case insensitive. A pattern without a slash checks each basename. Otherwise it checks the whole relative path. `*` and `?` can match across path segments. Bracket lists and negation are unsupported. Required files and launch paths use exact spelling. Keep the release folder stable while checking it.

**Outputs** include `grade`, `errors`, `warnings`, `manual`, `rules`, `files`, `bytes`, `godot-packs`, `godot-hits` and `digest`. The grade is `blocked`, `needs_review` or `local_checks_clear`. Invalid setup produces `invalid`. File and byte counts cover the accepted inventory and can be partial on a blocked build. The grade covers local files only.

Use `expected-digest: ${{ steps.check.outputs.digest }}` at a later handoff to compare file paths, sizes, contents, launch path, platform and non-Windows executable flags. First require a nonempty digest from a trusted successful check. A blank input disables comparison. Changing the checkout root or modification times is allowed. This digest is separate from a SteamPipe manifest, signature or upload confirmation.

## Reproduce a hidden Godot scene

Two exports can have identical filenames outside the package. One may still contain a full-game level. When you supply `godot-forbidden`, SteamPilot inspects the plain directory of each included standalone `.pck`. It matches both stored names and the logical path before `.remap` or `.import`. A case such as `Full/Storm.tscn.remap` therefore matches `res://Full/Storm.tscn`. Fix the export preset, rebuild and repeat the check.

From this checkout, give [the reproduction script](../scripts/verify_godot.py) an absolute path to a trusted Godot 4 editor. The script explicitly invokes that editor in headless mode on a disposable, synthetic project. The action and MCP never start Godot.

```sh
python -ISB scripts/verify_godot.py --godot /absolute/path/to/godot
```

The same two source scenes are exported twice with `--export-pack`. Only the second preset excludes `Full/*`. A text marker stands in for the Windows executable. No desktop export templates, Steam client or game launch are needed.

| Export | Loose files only | With the PCK rule |
|---|---|---|
| Both scenes | local_checks_clear | blocked, one matching scene |
| Full directory excluded | local_checks_clear | local_checks_clear |

For existing SteamPilot projects, add `build.godot_forbidden` with `pilot_configure`. This enables the same rule on ordinary SteamPipe checks and staged manifests. The fix is never to automatically exclude the entire pack.

### Coverage and limits

- The [reader](../src/steampilot/godot_pack.py) recognizes plain Godot 4 standalone directory formats 2, 3 and 4. It inspects path metadata only. It never extracts or executes an asset. It uses the layout documented by the [Godot reader](https://github.com/godotengine/godot/blob/4.7-stable/core/io/file_access_pack.cpp) and [packer](https://github.com/godotengine/godot/blob/4.7-stable/core/io/pck_packer.cpp).
- With pack rules enabled, a missing, inaccessible, malformed or unsupported standalone pack blocks the check. Embedded, sparse, encrypted and patch packs are outside coverage. The check cannot detect assets hidden under unrelated names or prove what is reachable during gameplay.
- Limits include 64 pack patterns, 64 packs, 100,000 entries per pack, 32 MiB of directory data per pack and 4,096 bytes per stored path. Results show up to 20 matching examples per pack. `godot-hits` counts all matching entries in fully checked packs.
- Ordinary inventory checks flag known sensitive filenames, links, empty or missing launchers, likely debugging files and standard unresolved Git LFS pointers. They cannot detect secrets in arbitrary file content. A normal check looks at file metadata, small possible LFS pointers and applicable macOS launch metadata. Reading all bytes is opt-in through digest comparison or fingerprinting.
- These checks do not inspect other archive formats, install the build, verify Steam account permissions or determine release approval.
