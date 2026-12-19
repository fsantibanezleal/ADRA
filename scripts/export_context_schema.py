"""Export the ``adra-context`` contract: its JSON Schema and examples of every document kind.

    python scripts/export_context_schema.py           # write the files
    python scripts/export_context_schema.py --check   # exit 1 when a file is missing or stale

The owner of the contract is ``adra/context/models.py``; this script only renders it to
``docs/contracts/adra-context.schema.json`` and ``docs/contracts/examples/context/``. The
examples come from the shipped synthetic corpus (``adra/data/context_corpus``): two rule
units, one corpus task, the manifest, two queries and the selections that the scope
decision table returns for them (one within its budget, one failing closed on a budget too
small for the pinned rules). The scope table needs nothing beyond the core install, every
input is fixed and the method is deterministic, so ``--check`` is a byte comparison.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adra.context import (
    CONTRACT,
    ContextQuery,
    ContextSettings,
    MethodSpec,
    context_schema,
    load_corpus,
    select,
)

CONTRACTS = REPO_ROOT / "docs" / "contracts"
SCHEMA_FILE = CONTRACTS / "adra-context.schema.json"
EXAMPLES = CONTRACTS / "examples" / "context"

# Units and the task shown as examples (ids in the shipped corpus).
PINNED_UNIT = "rules-act-prod-write-reviewed"
INCIDENT_PREFIX = "inc-"
QUERY = ContextQuery(
    task="Backfill payments for the last six months on prod.",
    workspace="platform", repository="ingest-payments", task_type="data_fix",
    environment="prod", action_classes=("read", "write", "deploy"), budget_tokens=1500)
FAIL_CLOSED_QUERY = ContextQuery(
    task="Deploy the nightly loader.", workspace="platform", repository="ingest-orders",
    task_type="release", environment="prod", action_classes=("read", "deploy", "promote"),
    budget_tokens=40)


def _dump(model) -> dict:
    return model.model_dump(mode="json")


def examples() -> dict[str, dict]:
    """File name -> example document. The name starts with the document kind."""
    corpus = load_corpus()
    by_id = corpus.rule_index()
    pinned = by_id[PINNED_UNIT]
    incident = next(r for r in corpus.rules if r.id.startswith(INCIDENT_PREFIX))
    task = next(t for t in corpus.tasks if "lexical_mismatch" in t.tags
                and "bilingual" not in t.tags)
    settings = ContextSettings()
    selected = select(QUERY, corpus, MethodSpec(name="scope_table"), settings)
    failed = select(FAIL_CLOSED_QUERY, corpus, MethodSpec(name="scope_table"), settings)
    return {
        "rule_unit.pinned.json": _dump(pinned),
        "rule_unit.incident.json": _dump(incident),
        "context_query.json": _dump(QUERY),
        "context_query.fail_closed.json": _dump(FAIL_CLOSED_QUERY),
        "context_selection.selected.json": _dump(selected),
        "context_selection.fail_closed.json": _dump(failed),
        "context_task.json": _dump(task),
        "corpus_manifest.json": _dump(corpus.manifest),
    }


def _render(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def rendered() -> dict[Path, str]:
    files = {SCHEMA_FILE: _render(context_schema())}
    for name, document in examples().items():
        files[EXAMPLES / name] = _render(document)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when a contract file is missing or stale")
    args = parser.parse_args(argv)
    files = rendered()
    expected_examples = {p.name for p in files if p.parent == EXAMPLES}
    if args.check:
        stale = [p for p, text in files.items()
                 if not p.is_file() or p.read_text(encoding="utf-8") != text]
        extra = sorted(p.name for p in EXAMPLES.glob("*.json")
                       if p.name not in expected_examples) if EXAMPLES.is_dir() else []
        for p in stale:
            print(f"stale or missing: {p.relative_to(REPO_ROOT).as_posix()}")
        for name in extra:
            print(f"unexpected example: docs/contracts/examples/context/{name}")
        if stale or extra:
            print("run: python scripts/export_context_schema.py")
            return 1
        print(f"{CONTRACT}: schema and {len(expected_examples)} examples are current")
        return 0
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()} and "
          f"{len(expected_examples)} examples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
