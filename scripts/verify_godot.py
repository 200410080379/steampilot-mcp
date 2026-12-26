"""Reproduce a hidden demo leak and its fix with an explicit headless Godot editor."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from steampilot.preflight import check_build

PROJECT = """config_version=5

[application]
config/name="Pilot export fixture"
run/main_scene="res://Demo/Start.tscn"
config/features=PackedStringArray("4.4", "GL Compatibility")

[rendering]
renderer/rendering_method="gl_compatibility"
"""

PRESET = """[preset.0]
name="Windows Desktop"
platform="Windows Desktop"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter="{exclude}"
export_path="../shipping/Parcel.exe"

[preset.0.options]
binary_format/architecture="x86_64"
binary_format/embed_pck=false
"""


def _pack(editor, root, name, exclude):
    source = root / "project"
    folder = root / name
    folder.mkdir()
    target = folder / "Parcel.pck"
    (source / "export_presets.cfg").write_text(PRESET.format(exclude=exclude), encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"),
    }
    result = subprocess.run(
        [
            str(editor),
            "--headless",
            "--path",
            str(source),
            "--export-pack",
            "Windows Desktop",
            str(target),
        ],
        cwd=root,
        env=env,
        timeout=90,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode or not target.is_file():
        raise RuntimeError("Headless pack export failed. Use a supported Godot 4 editor.")
    # Data-only export: this deliberately inert marker is never executed.
    (folder / "Parcel.exe").write_bytes(b"Launch path fixture only")
    args = {
        "directory": name,
        "platform": "windows",
        "launch": "Parcel.exe",
        "required": ["Parcel.pck"],
        "forbidden": ["Full/*"],
    }
    outside = check_build(root, **args)
    inside = check_build(root, **args, godot_forbidden=["res://Full/Storm.tscn"])
    if not outside["ok"] or inside["godot_pack_check"]["incomplete"]:
        raise RuntimeError("Could not evaluate the full control and pack directory")
    return {
        "loose_check": outside["grade"],
        "pack_check": inside["grade"],
        "pack_version": int.from_bytes(target.read_bytes()[4:8], "little"),
        "entries": inside["godot_pack_check"]["entries"],
        "hits": inside["godot_pack_check"]["hits"],
        "matched": [issue["path"] for issue in inside["issues"]],
    }


def verify(editor: Path):
    if not editor.is_absolute() or not editor.is_file():
        raise ValueError("Supply the absolute path of a trusted Godot executable")
    editor = editor.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="steampilot-pack-") as parent:
        root = Path(parent).resolve()
        (root / "home").mkdir()
        source = root / "project"
        source.mkdir()
        (source / "project.godot").write_text(PROJECT, encoding="utf-8")
        for scene in ("Demo/Start.tscn", "Full/Storm.tscn"):
            path = source / scene
            path.parent.mkdir()
            path.write_text(
                f'[gd_scene format=3]\n\n[node name="{path.stem}" type="Node"]\n', encoding="utf-8"
            )
        edge = _pack(editor, root, "shipping", "")
        control = _pack(editor, root, "filtered", "Full/*")
        if (
            edge["hits"] != 1
            or edge["pack_check"] != "blocked"
            or control["hits"]
            or control["pack_check"] != "local_checks_clear"
        ):
            raise RuntimeError("Unexpected results for the two export presets")
        return {"edge": edge, "control": control, "game_executed": False, "steam": "not_requested"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--godot", type=Path, required=True, help="Absolute path to a trusted Godot editor binary"
    )
    print(json.dumps(verify(parser.parse_args().godot), indent=2))


if __name__ == "__main__":
    main()
