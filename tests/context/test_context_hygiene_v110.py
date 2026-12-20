"""Must-refute checks on the sources of scope-gated conformal rule selection and the
plan-first rule gate: no tier names, no private names or machine paths, no environment
read, every model call through the chat model seam, and no optional dependency imported at
module level."""

from __future__ import annotations

import hashlib
import re

from _helpers import REPO_ROOT
from test_context_hygiene import TIER_PATTERNS, _private_digests

PACKAGE = REPO_ROOT / "adra" / "context"
CODE = [*sorted((PACKAGE / "plan_gate").glob("*.py")), PACKAGE / "conformal.py",
        PACKAGE / "preflight.py"]
SURFACES = [
    *CODE,
    PACKAGE / "models.py", PACKAGE / "selection.py", PACKAGE / "evaluate.py",
    PACKAGE / "cli.py",
    REPO_ROOT / "adra" / "data" / "context_corpus" / "plan_gate.jsonl",
    REPO_ROOT / "adra" / "data" / "context_corpus" / "README.md",
    REPO_ROOT / "docs" / "contracts" / "adra-plan-gate.schema.json",
    *sorted((REPO_ROOT / "docs" / "contracts" / "examples" / "plan_gate").glob("*.json")),
    REPO_ROOT / "docs" / "methodologies" / "09_conformal-rule-selection.md",
    REPO_ROOT / "docs" / "methodologies" / "10_plan-first-rule-gate.md",
    *sorted((REPO_ROOT / "docs" / "adr").glob("ADR-001[3-6]-*.md")),
    *sorted((REPO_ROOT / "docs" / "results" / "context").glob("synthetic-1.1.0.*")),
]


def test_the_new_surfaces_exist():
    for path in SURFACES:
        assert path.is_file(), f"missing: {path.relative_to(REPO_ROOT)}"
    assert len(list((REPO_ROOT / "docs" / "adr").glob("ADR-001[3-6]-*.md"))) == 4
    assert len(list((REPO_ROOT / "docs" / "results" / "context").glob(
        "synthetic-1.1.0.*"))) == 2


def test_no_tier_name_private_name_or_machine_path():
    digests = _private_digests()
    for path in SURFACES:
        text = path.read_text(encoding="utf-8")
        for pattern in TIER_PATTERNS:
            match = pattern.search(text)
            assert match is None, f"{path.relative_to(REPO_ROOT)}: {match.group(0)!r}"
        assert not re.search(r"\b[A-Za-z]:[\\/](Users|Repos|Data)\b", text), path.name
        for word in set(re.findall(r"[a-z0-9_]+", text.lower())):
            assert hashlib.sha256(word.encode("utf-8")).hexdigest() not in digests, \
                f"{path.relative_to(REPO_ROOT)}: forbidden word"


def test_the_new_code_never_reads_the_environment():
    for path in CODE:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"os\.environ|os\.getenv|getenv\(", text), path.name


def test_models_are_called_only_through_the_seam():
    for path in CODE:
        text = path.read_text(encoding="utf-8")
        for forbidden in (".generate(", "generate_with_usage(", "run_sync(", "messages.create(",
                          "import anthropic", "import openai"):
            assert forbidden not in text, f"{path.name} calls {forbidden}"
    assert "invoke_text(" in (PACKAGE / "plan_gate" / "verifier.py").read_text(encoding="utf-8")
    arms = (PACKAGE / "plan_gate" / "arms.py").read_text(encoding="utf-8")
    assert "invoke_text(" in arms and "llm_critique(" in arms


def test_no_optional_dependency_at_module_level():
    for path in CODE:
        text = path.read_text(encoding="utf-8")
        for module in ("numpy", "bm25s", "fastembed", "anthropic"):
            assert not re.search(rf"^(import {module}|from {module}\b)", text, re.MULTILINE), \
                f"{path.name} imports {module} at module level"


def test_conformance_does_no_io():
    text = (PACKAGE / "plan_gate" / "conformance.py").read_text(encoding="utf-8")
    for forbidden in ("open(", "read_text", "write_text", "Path(", "subprocess", "socket",
                      "invoke_text", "time.sleep"):
        assert forbidden not in text, forbidden
