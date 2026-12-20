"""Must-refute checks of the context-assembly unit that are properties of the source:
no tier names, no private names or machine paths, the test embedder unreachable from the
shipped code, no environment read outside the settings builder, and every model call
through the chat model seam."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from _helpers import REPO_ROOT

PACKAGE = REPO_ROOT / "adra" / "context"
SURFACES = [
    *sorted(PACKAGE.glob("*.py")),
    *sorted((REPO_ROOT / "adra" / "data" / "context_corpus").glob("*")),
    *sorted((REPO_ROOT / "docs" / "results" / "context").glob("*")),
    *sorted((REPO_ROOT / "docs" / "contracts" / "examples" / "context").glob("*")),
    REPO_ROOT / "docs" / "contracts" / "adra-context.schema.json",
    REPO_ROOT / "docs" / "methodologies" / "06_scope-decision-table.md",
    REPO_ROOT / "docs" / "methodologies" / "07_hybrid-retrieval.md",
    REPO_ROOT / "docs" / "methodologies" / "08_context-evaluation-protocol.md",
    REPO_ROOT / "scripts" / "build_context_corpus.py",
    REPO_ROOT / "scripts" / "export_context_schema.py",
    *sorted((REPO_ROOT / "docs" / "adr").glob("ADR-001[0-2]-*.md")),
]

# Ladder labels that must never name a method (written as patterns, not as prose).
TIER_PATTERNS = [
    re.compile(r"\bclassical\b", re.IGNORECASE),
    re.compile(r"\bSOTA\b"),
    re.compile(r"\bstate[ -]of[ -]the[ -]art\b", re.IGNORECASE),
    re.compile(r"\bBS-\d\b"),
    re.compile(r"\bbeyond[ -]state\b", re.IGNORECASE),
]

def _texts():
    for path in SURFACES:
        assert path.is_file(), f"missing: {path.relative_to(REPO_ROOT)}"
        yield path, path.read_text(encoding="utf-8")


def test_no_tier_name_appears_in_the_unit():
    for path, text in _texts():
        for pattern in TIER_PATTERNS:
            match = pattern.search(text)
            assert match is None, f"{path.relative_to(REPO_ROOT)}: {match.group(0)!r}"


def test_no_private_name_or_machine_path_appears_in_the_unit():
    digests = _private_digests()
    for path, text in _texts():
        assert not re.search(r"\b[A-Za-z]:[\\/](Users|Repos|Data)\b", text), path.name
        for word in set(re.findall(r"[a-z0-9_]+", text.lower())):
            digest = hashlib.sha256(word.encode("utf-8")).hexdigest()
            assert digest not in digests, f"{path.relative_to(REPO_ROOT)}: forbidden word"


def _private_digests() -> set[str]:
    data = REPO_ROOT / "tests" / "data" / "context" / "forbidden_word_digests.txt"
    return {line.strip() for line in data.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def test_the_test_embedder_is_unreachable_from_the_package():
    from adra.context.embeddings import EMBEDDER_BACKENDS

    assert set(EMBEDDER_BACKENDS) == {"fastembed"}
    for path in (REPO_ROOT / "adra").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "HashingTestEmbedder" not in text, path
        assert "_context_doubles" not in text, path
        assert not re.search(r"^\s*(from|import)\s+tests\b", text, re.MULTILINE), path


def test_only_the_settings_builder_reads_the_environment():
    for path in sorted(PACKAGE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        hits = re.findall(r"os\.environ|os\.getenv|getenv\(", text)
        if path.name == "settings.py":
            assert text.count("os.environ") == 1, "settings.py reads os.environ once"
            assert "getenv" not in text
        else:
            assert not hits, f"{path.name} reads the environment"


def test_models_are_called_only_through_the_seam():
    for path in sorted(PACKAGE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for forbidden in (".generate(", "generate_with_usage(", "run_sync(", "messages.create("):
            assert forbidden not in text, f"{path.name} calls {forbidden}"
    assert "invoke_text(" in (PACKAGE / "rerank.py").read_text(encoding="utf-8")
    assert "invoke_text(" in (PACKAGE / "retrieval.py").read_text(encoding="utf-8")


def test_the_package_imports_no_optional_dependency_at_module_level():
    for path in sorted(PACKAGE.glob("*.py")):
        tree_text = path.read_text(encoding="utf-8")
        for module in ("numpy", "bm25s", "fastembed", "anthropic"):
            assert not re.search(rf"^(import {module}|from {module}\b)", tree_text,
                                 re.MULTILINE), f"{path.name} imports {module} at module level"


def test_digest_file_has_entries():
    assert _private_digests(), "tests/data/context/forbidden_word_digests.txt is empty"
    assert Path(REPO_ROOT / "tests" / "data" / "context" / "forbidden_word_digests.txt").is_file()
