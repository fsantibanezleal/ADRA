"""I-01: the engine version comes from the installed distribution metadata."""

from __future__ import annotations

from importlib import metadata

from _helpers import REPO_ROOT

import adra


def test_version_equals_installed_distribution_version() -> None:
    assert adra.__version__ == metadata.version("adra")


def test_display_version_converts_to_pep440() -> None:
    from adra import _version

    assert _version.pep440_from_display("0.06.000") == "0.6.0"
    assert _version.pep440_from_display("1.10.002") == "1.10.2"
    assert _version.pep440_from_display("0.6.0") == "0.6.0"


def test_version_file_is_the_fallback_without_metadata(monkeypatch) -> None:
    from adra import _version

    def missing(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(_version.metadata, "version", missing)
    display = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert _version.resolve_version() == _version.pep440_from_display(display)


def test_metadata_wins_over_the_version_file(monkeypatch) -> None:
    from adra import _version

    monkeypatch.setattr(_version.metadata, "version", lambda name: "9.9.9")
    assert _version.resolve_version() == "9.9.9"
