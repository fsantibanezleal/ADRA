"""Issue 54: public names for the connector registries and the secret patterns.

``adra.connectors.DATA_CONNECTORS`` and ``REPO_CONNECTORS`` are read-only tuples and
``adra.rules_pack.secret_patterns()`` returns the compiled ``(label, pattern)`` pairs. The
private names ``_DATA``, ``_REPO`` and ``_SECRETS`` stay as aliases for one minor release,
used exactly as an embedding application uses them today.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def test_the_connector_registries_are_public_read_only_tuples() -> None:
    from adra import connectors

    assert connectors.DATA_CONNECTORS == ("databricks", "azure", "emulator")
    assert connectors.REPO_CONNECTORS == ("github", "azure_devops", "emulator")
    for name in ("DATA_CONNECTORS", "REPO_CONNECTORS"):
        assert name in connectors.__all__
        value = getattr(connectors, name)
        assert isinstance(value, tuple)
        with pytest.raises(TypeError):
            value[0] = "other"  # type: ignore[index]


def test_the_private_registry_names_are_aliases_until_their_deprecation_release() -> None:
    from adra.connectors import _DATA, _REPO, DATA_CONNECTORS, REPO_CONNECTORS

    assert _DATA is DATA_CONNECTORS and _REPO is REPO_CONNECTORS
    assert tuple(_DATA) == ("databricks", "azure", "emulator")  # an embedder's own use


def test_the_secret_patterns_are_public() -> None:
    from adra import rules_pack
    from adra.rules_pack import _SECRETS, secret_patterns

    assert "secret_patterns" in rules_pack.__all__
    patterns = secret_patterns()
    assert isinstance(patterns, tuple) and patterns
    for label, rx in patterns:
        assert isinstance(label, str) and label
        assert isinstance(rx, re.Pattern)
    # the private alias stays usable as an embedder uses it today
    assert [(str(label), rx) for label, rx in _SECRETS] == list(patterns)
    token = "gh" + "p_" + "A" * 36
    assert any(rx.search(f"token: {token}") for _, rx in patterns)
    assert not any(rx.search("a plain sentence with no secret") for _, rx in patterns)


def test_a_change_to_the_returned_patterns_cannot_reach_the_engine() -> None:
    from adra.rules_pack import secret_patterns

    first = secret_patterns()
    with pytest.raises((TypeError, AttributeError)):
        first.append(("x", re.compile("x")))  # type: ignore[attr-defined]
    assert secret_patterns() == first


def test_the_public_names_are_documented() -> None:
    shapes = (REPO / "docs" / "data-contract" / "02_connector-shapes.md").read_text(
        encoding="utf-8")
    for name in ("DATA_CONNECTORS", "REPO_CONNECTORS", "check_sql", "check_kql",
                 "allow_write", "allow_external"):
        assert name in shapes, name
    secrets = (REPO / "docs" / "security" / "04_secret-handling.md").read_text(encoding="utf-8")
    assert "secret_patterns()" in secrets


def test_the_changelog_records_the_deprecated_aliases() -> None:
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    # The release that deprecated the private names records them under its own "Deprecated"
    # heading; the section is found by its content, not by its name, so it survives the
    # release that turns "Unreleased" into a version.
    sections = text.split("\n## [")[1:]
    deprecated = [s.split("### Deprecated", 1)[1].split("\n### ", 1)[0] for s in sections if "### Deprecated" in s]
    assert any(all(f"`{name}`" in block for name in ("_DATA", "_REPO", "_SECRETS")) for block in deprecated)
