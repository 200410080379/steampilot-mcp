"""Check the plain directory of a standalone Godot 4 resource pack.

Only the header and directory are interpreted. No entry is extracted or executed.
Format reference: Godot 4.7, core/io/file_access_pack.cpp and core/io/pck_packer.cpp.
"""

from __future__ import annotations

import os
import stat
import struct
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

MAX_ENTRIES = 100_000
MAX_DIRECTORY = 32 * 1024 * 1024
MAX_PATH = 4096
MAX_EXAMPLES = 20


def _read(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Incomplete pack directory")
    return data


def _number(stream: BinaryIO) -> int:
    return int.from_bytes(_read(stream, 4), "little")


def _resource(data: bytes) -> str:
    text = data.rstrip(b"\0").decode("utf-8").removeprefix("res://")
    if any(ord(c) < 32 or c in ":\\\x7f" for c in text) or any(
        part in ("", ".", "..") for part in text.split("/")
    ):
        raise ValueError("Invalid resource path")
    return unicodedata.normalize("NFC", text)


def _inspect(stream: BinaryIO, size: int, matches: Callable[[str], bool]) -> dict:
    magic, version, major, _, _, flags, base = struct.unpack("<4s5IQ", _read(stream, 32))
    if magic != b"GDPC" or major != 4 or version not in (2, 3, 4) or flags not in (0, 2):
        raise ValueError("Expected a standalone plain Godot 4 pack")
    if version == 2:
        directory = 96
        limit = base or size
    else:
        directory = int.from_bytes(_read(stream, 8), "little")
        if not 104 <= base <= directory <= size - 4:
            raise ValueError("Invalid pack layout")
        limit = size
    if not directory + 4 <= limit <= size:
        raise ValueError("Invalid pack directory bounds")
    limit = min(limit, directory + MAX_DIRECTORY)
    stream.seek(directory)
    count = _number(stream)
    if not 1 <= count <= MAX_ENTRIES or count * 41 > limit - stream.tell():
        raise ValueError("Invalid pack entry count")
    hits = 0
    examples = []
    first_data = size
    for _ in range(count):
        length = _number(stream)
        if not 1 <= length <= MAX_PATH or stream.tell() + length + 36 > limit:
            raise ValueError("Invalid directory entry length")
        name = _resource(_read(stream, length))
        offset, length, entry_flags = struct.unpack("<QQ16xI", _read(stream, 36))
        if entry_flags or base + offset + length > (size if version == 2 else directory):
            raise ValueError("Unsupported entry or invalid bounds")
        first_data = min(first_data, base + offset)
        # Exported scenes and imported assets often leave only their mapping file
        # at the original resource path. Check the stored and logical names.
        alias = (
            name.removesuffix(".remap") if name.endswith(".remap") else name.removesuffix(".import")
        )
        if matches(name) or (alias != name and matches(alias)):
            hits += 1
            if len(examples) < MAX_EXAMPLES:
                examples.append(name)
    if version == 2 and first_data < stream.tell():
        raise ValueError("Directory and data overlap")
    return {"version": version, "entries": count, "hits": hits, "examples": examples}


def inspect(path: Path, expected_size: int, matches: Callable[[str], bool]) -> dict:
    """Inspect one regular file and reject a concurrent replacement."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != expected_size:
        raise ValueError("Expected an unchanged regular file")
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("Pack changed before inspection")
        result = _inspect(stream, before.st_size, matches)
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (
        after.st_size,
        after.st_mtime_ns,
    ) or not os.path.samestat(after, path.lstat()):
        raise ValueError("Pack changed during inspection")
    return result
