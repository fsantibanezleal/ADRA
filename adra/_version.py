"""The engine version (improvement I-01).

The version is read from the installed distribution metadata, so ``adra.__version__``
always names the package that is actually running. The repository's ``VERSION`` file
(display format ``X.XX.XXX``) is only the fallback for a source tree that is imported
without being installed.
"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path

DISTRIBUTION = "adra"
_VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def pep440_from_display(display: str) -> str:
    """Normalize the display version (``0.06.000``) to PEP 440 (``0.6.0``).

    A value that is already PEP 440 passes through unchanged.
    """
    parts = display.strip().split(".")
    if parts and all(p.isdigit() for p in parts):
        return ".".join(str(int(p)) for p in parts)
    return display.strip()


def resolve_version() -> str:
    """The installed distribution version, else the ``VERSION`` file, else ``0+unknown``."""
    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        pass
    try:
        return pep440_from_display(_VERSION_FILE.read_text(encoding="utf-8"))
    except OSError:
        return "0+unknown"
