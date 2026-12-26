"""Materialize the bundled Sky Parcel sample for a single read-only MCP session."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from . import project
from .common import CONFIG, linked, safe

# Explicit names protect editable installs from accidentally copying a developer's
# private local history, game files, logs or credentials into a demo session.
FILES = (
    CONFIG,
    "localization/steam.json",
    "payload/windows/Full/storm.txt",
    "payload/windows/Routes/harbor.txt",
    "payload/windows/SkyParcel.bin",
    "reports/sales.csv",
    "reports/wishlists.csv",
)


_EXPECTED = "556e4addb54fc19d3cd73c62d1b28273e2210f6eaa10268789cd013f7d6efa95"


def _source() -> Path:
    package = Path(__file__).resolve().parent
    bundled = package / "_demo"
    if bundled.is_dir() and not linked(bundled):
        return bundled
    # An editable installation uses the checked-in fixtures. Never use the
    # caller's working directory or STEAMPILOT_PROJECT as a fallback.
    if package.parent.name == "src":
        checkout = package.parent.parent
        if (checkout / "pyproject.toml").is_file():
            return safe(checkout, "examples/demo")
    raise ValueError("The Sky Parcel demo is missing. Reinstall the official wheel.")


@contextmanager
def sample_project() -> Iterator[Path]:
    """Bind a fresh sample, leaving both the installation and the caller untouched."""
    src = _source()
    with TemporaryDirectory(prefix="steampilot-sample-") as folder:
        root = Path(folder).resolve() / "SkyParcel"
        root.mkdir()
        digest = sha256()
        for name in FILES:
            # uv can hard-link package data into its cache. Only accept these
            # named inputs. Hand the workspace new, single-link files.
            path = safe(src, Path(name).parent) / Path(name).name
            if linked(path) or not path.is_file():
                raise ValueError("Invalid Sky Parcel sample file.")
            with path.open("rb") as handle:
                data = handle.read(256_001)
            if len(data) > 256_000:
                raise ValueError("Oversized Sky Parcel sample file.")
            if not name.endswith(".bin"):
                data = data.replace(b"\r\n", b"\n")
            digest.update(name.encode() + b"\0" + data + b"\0")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if digest.hexdigest() != _EXPECTED:
            raise ValueError("Sky Parcel contents changed. Use a clean release for --demo.")
        cfg = project.read(root)
        if not cfg["sample"] or cfg["kind"] != "demo" or cfg["app_id"] != 999901:
            raise ValueError("Refusing to serve a modified, non-sample project as the demo.")
        yield root
