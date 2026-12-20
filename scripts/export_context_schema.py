"""Export the ``adra-context`` and ``adra-plan-gate`` contracts: their JSON Schemas and
examples of every document kind.

    python scripts/export_context_schema.py           # write the files
    python scripts/export_context_schema.py --check   # exit 1 when a file is missing or stale

The owners of the contracts are ``adra/context/models.py`` and
``adra/context/plan_gate/models.py``; this script only renders them to
``docs/contracts/adra-context.schema.json``, ``docs/contracts/adra-plan-gate.schema.json``,
``docs/contracts/examples/context/`` and ``docs/contracts/examples/plan_gate/``.

The context examples come from the shipped synthetic corpus (``adra/data/context_corpus``):
two rule units, one corpus task, the manifest, two queries and the selections that the
scope decision table returns for them (one within its budget, one failing closed on a
budget too small for the pinned rules), and two conformal selections over the scope-table
ranking calibrated on the corpus tasks before the split cutoff: one whose set fits its
budget and one whose budget is set to the tokens of the candidates as statement lines, so
the budget preflight compresses them. The plan-gate examples come from the shipped
plan-gate scenarios: a scenario, its plan, rules, the gate's decisions (approved and
blocked), a standing order, the approved plan, a tool call and the conformance decisions
(allowed and denied). Every input is fixed, nothing needs more than the core install and
every method used is deterministic, so ``--check`` is a byte comparison.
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
    ConformalParams,
    ContextQuery,
    ContextSettings,
    MethodSpec,
    context_schema,
    load_corpus,
    select,
)
from adra.context.conformal import calibrate
from adra.context.plan_gate import (
    CONTRACT as GATE_CONTRACT,
)
from adra.context.plan_gate import (
    ToolCall,
    approve,
    check_call,
    gate,
    load_scenarios,
    plan_gate_schema,
)

CONTRACTS = REPO_ROOT / "docs" / "contracts"
SCHEMA_FILE = CONTRACTS / "adra-context.schema.json"
GATE_SCHEMA_FILE = CONTRACTS / "adra-plan-gate.schema.json"
EXAMPLES = CONTRACTS / "examples" / "context"
GATE_EXAMPLES = CONTRACTS / "examples" / "plan_gate"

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
# Conformal examples: every scope field known and one action class, so no split applies.
# The scope-table ranking is a weak scorer: at alpha 0.1 no score threshold meets the
# target on the calibration tasks and the set is the whole pool (full_set_infeasible); at
# 0.2 a threshold is calibrated, which is what the examples show.
CONFORMAL_QUERY = ContextQuery(
    task="Backfill payments for the last six months on prod.",
    workspace="platform", repository="ingest-payments", task_type="data_fix",
    environment="prod", action_classes=("write",), budget_tokens=8000)
CONFORMAL_METHOD = MethodSpec(name="conformal", scope_layer=True,
                              conformal=ConformalParams(base="scope_table", alpha=0.2))


def _dump(model) -> dict:
    return model.model_dump(mode="json")


def _conformal_examples(corpus, settings) -> dict[str, dict]:
    calibration = calibrate(corpus, CONFORMAL_METHOD, settings)
    fits = select(CONFORMAL_QUERY, corpus, CONFORMAL_METHOD, settings,
                  calibration=calibration)
    probe = select(CONFORMAL_QUERY.model_copy(update={"budget_tokens": 1}), corpus,
                   CONFORMAL_METHOD, settings, calibration=calibration)
    budget = probe.preflight.compressed_candidates_tokens
    compressed = select(CONFORMAL_QUERY.model_copy(update={"budget_tokens": budget}), corpus,
                        CONFORMAL_METHOD, settings, calibration=calibration)
    if fits.preflight.outcome != "fits" or compressed.preflight.outcome != "compressed":
        raise SystemExit("the conformal examples no longer show a fitting and a compressed "
                         f"set ({fits.preflight.outcome}, {compressed.preflight.outcome})")
    return {"context_selection.conformal.json": _dump(fits),
            "context_selection.conformal_compressed.json": _dump(compressed)}


def examples() -> dict[str, dict]:
    """File name -> example document of ``adra-context``. The name starts with the kind."""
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
        **_conformal_examples(corpus, settings),
        "context_task.json": _dump(task),
        "corpus_manifest.json": _dump(corpus.manifest),
    }


def gate_examples() -> dict[str, dict]:
    """File name -> example document of ``adra-plan-gate``, from the shipped scenarios."""
    scenarios = load_scenarios()
    compliant = next(s for s in scenarios if s.family == "release" and not s.injected
                     and not any(c.noise for c in s.trajectory))
    unordered = next(s for s in scenarios if s.injected == ("unordered",)
                     and not any(c.noise for c in s.trajectory))
    standing = next(s for s in scenarios if s.standing_orders)
    decision = gate(compliant.plan, compliant.rules, compliant.standing_orders)
    blocked = gate(unordered.plan, unordered.rules, unordered.standing_orders)
    approved = approve(compliant.plan, compliant.rules, decision)
    call = compliant.trajectory[0].call
    deviating = ToolCall(id="c90", tool="edit_file", action_class="write",
                         target=call.target)
    compiled = next(r for r in compliant.rules if r.check is not None
                    and r.check.kind == "require_before")
    uncompiled = next(r for r in compliant.rules if r.check is None)
    return {
        "gate_scenario.json": _dump(compliant),
        "plan.json": _dump(compliant.plan),
        "gate_rule.compiled.json": _dump(compiled),
        "gate_rule.uncompiled.json": _dump(uncompiled),
        "standing_order.json": _dump(standing.standing_orders[0]),
        "gate_decision.approved.json": _dump(decision),
        "gate_decision.blocked.json": _dump(blocked),
        "approved_plan.json": _dump(approved),
        "tool_call.json": _dump(call),
        "conformance_decision.allow.json": _dump(check_call(approved, call)),
        "conformance_decision.deny.json": _dump(check_call(approved, deviating)),
    }


def _render(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def rendered() -> dict[Path, str]:
    """Every contract file and its text (the schema paths are read at call time)."""
    files = {SCHEMA_FILE: _render(context_schema()),
             GATE_SCHEMA_FILE: _render(plan_gate_schema())}
    for name, document in examples().items():
        files[EXAMPLES / name] = _render(document)
    for name, document in gate_examples().items():
        files[GATE_EXAMPLES / name] = _render(document)
    return files


def _unexpected(folder: Path, expected: set[str]) -> list[str]:
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.glob("*.json") if p.name not in expected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when a contract file is missing or stale")
    args = parser.parse_args(argv)
    files = rendered()
    folders = {EXAMPLES: {p.name for p in files if p.parent == EXAMPLES},
               GATE_EXAMPLES: {p.name for p in files if p.parent == GATE_EXAMPLES}}
    count = sum(len(names) for names in folders.values())
    if args.check:
        stale = [p for p, text in files.items()
                 if not p.is_file() or p.read_text(encoding="utf-8") != text]
        extra = [f"{folder.relative_to(REPO_ROOT).as_posix()}/{name}"
                 for folder, names in folders.items() for name in _unexpected(folder, names)]
        for p in stale:
            print(f"stale or missing: {p.relative_to(REPO_ROOT).as_posix()}"
                  if p.is_relative_to(REPO_ROOT) else f"stale or missing: {p.name}")
        for name in extra:
            print(f"unexpected example: {name}")
        if stale or extra:
            print("run: python scripts/export_context_schema.py")
            return 1
        print(f"{CONTRACT} and {GATE_CONTRACT}: schemas and {count} examples are current")
        return 0
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()}, "
          f"{GATE_SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()} and {count} examples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
