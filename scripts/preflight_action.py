"""GitHub Action bridge. Publish only fixed codes, counters and optional digests."""

import os
import sys
from pathlib import Path

if sys.version_info < (3, 11):  # noqa: UP036 - direct execution without an installed package
    raise SystemExit("SteamPilot preflight needs Python 3.11 or newer.")

# The action starts Python with -ISB. Load code only from the action checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from steampilot.preflight import check_build

_HINTS = {
    "pipe.bundle": "Check CFBundleExecutable and signing on a Mac.",
    "pipe.bundle_metadata": "Check Info.plist and CFBundleExecutable in the exported app.",
    "pipe.collision": "Resolve paths with the same normalized case and spelling.",
    "pipe.debug": "Review debug symbols, logs and crash dumps before shipping.",
    "pipe.demo_forbidden": "A file matches the forbidden list. Recheck the export rules.",
    "pipe.empty": "The inventory contains no eligible files.",
    "pipe.launch_empty": "The entry point is empty. Rebuild it.",
    "pipe.launch_missing": "Check the exact case and location of the launch file.",
    "pipe.lfs_pointer": "Materialize Git LFS assets before exporting the game.",
    "pipe.link": "Replace links with standalone release files.",
    "pipe.mode": "Confirm execute permission on the target system.",
    "pipe.payload_changed": "Compare build contents, target platform and launch path with the reviewed build.",
    "pipe.pck_forbidden": "A Godot pack contains a forbidden path. Review the export preset and rebuild.",
    "pipe.pck_missing": "No standalone .pck file was available for the requested directory check.",
    "pipe.pck_unchecked": "Could not check a complete, plain Godot 4 pack directory. Verify the export.",
    "pipe.private_dir": "Remove private project directories from the build.",
    "pipe.required_empty": "A required file is empty. Check the build step.",
    "pipe.required_missing": "A required file was not found with the specified spelling.",
    "pipe.sensitive": "Remove private files or development credentials from the build.",
}


def _lines(key):
    return [line for line in os.environ.get(key, "").splitlines() if line.strip()]


def _outputs(fields):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.writelines(f"{name}={value}\n" for name, value in fields.items())


def main():
    gate = os.environ.get("PILOT_GATE", "error")
    fingerprint = os.environ.get("PILOT_FINGERPRINT", "false")
    if gate not in ("error", "warning", "never") or fingerprint not in ("true", "false"):
        raise ValueError("Invalid action policy")
    data = check_build(
        Path(os.environ["GITHUB_WORKSPACE"]),
        directory=os.environ["PILOT_DIR"],
        platform=os.environ["PILOT_OS"],
        launch=os.environ["PILOT_LAUNCH"],
        required=_lines("PILOT_REQUIRED"),
        forbidden=_lines("PILOT_FORBIDDEN"),
        godot_forbidden=_lines("PILOT_GODOT_FORBIDDEN"),
        fingerprint=fingerprint == "true",
        expected_digest=os.environ.get("PILOT_EXPECTED") or None,
    )
    counts = data["counts"]
    if data["rules"].keys() - _HINTS.keys():
        raise ValueError("Unknown inventory result")
    _outputs(
        {
            "grade": data["grade"],
            "errors": counts["error"],
            "warnings": counts["warn"],
            "manual": counts["manual"],
            "rules": ",".join(data["rules"]),
            "godot_packs": data["godot_pack_check"]["checked"],
            "godot_hits": data["godot_pack_check"]["hits"],
            "files": data["files"],
            "bytes": data["bytes"],
            "digest": data["digest"] or "",
        }
    )
    print(
        f"SteamPilot local build check: {data['grade']}  "
        f"errors={counts['error']}  warnings={counts['warn']}  manual={counts['manual']}"
    )
    packs = data["godot_pack_check"]
    if packs["requested"]:
        print(
            f"Godot packs checked={packs['checked']}  entries={packs['entries']}  matching={packs['hits']}"
        )
    for code, total in data["rules"].items():
        print(f"  {code} ({total})  {_HINTS[code]}")
    print("The game was not started. Steam was not contacted.")
    return int(gate != "never" and (not data["ok"] or (gate == "warning" and counts["warn"] > 0)))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyError, OSError, TypeError, ValueError, RecursionError, RuntimeError):
        # Input, exception messages, paths and credentials do not belong in public logs.
        if "GITHUB_OUTPUT" in os.environ:
            try:
                _outputs({"grade": "invalid"})
            except OSError:
                pass
        print(
            "Cannot inspect the payload. Check inputs, workspace-relative paths and file permissions.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
