"""``python -m adra context``: select the rules of one query, gate a plan, check a tool call,
or evaluate the methods.

    python -m adra context select --query query.json [--method hybrid+scope]
    python -m adra context select --query '{"task": "...", "budget_tokens": 4000}' --method bm25+scope
    python -m adra context select --query query.json --method conformal [--base hybrid] [--alpha 0.1] [--weighting none]
    python -m adra context gate --plan plan.json --rules rules.json [--orders orders.json] [--approved-out approved.json]
    python -m adra context check-call --plan approved.json --call call.json [--history calls.json]
    python -m adra context evaluate --out docs/results/context/<name>.json [--arms a,b,...]

``select`` prints the :class:`~adra.context.models.ContextSelection` as JSON and exits 0 when
the rules were selected, 2 when the selection failed closed (the pinned rules alone exceed
the budget, or the conformal set did not fit and the budget preflight split, compressed or
escalated it) and 1 when the query or the corpus is invalid or a component is missing.
``--method`` takes an arm name of the harness (``scope_table``, ``static_set``, ``bm25``,
``hybrid``, each with ``+scope`` for the scope decision table as the mandatory layer, the
ablations such as ``hybrid+scope-no_dense``, and the conformal arms such as
``conformal_a0.10``) or ``conformal``, scope-gated conformal rule selection with the options
``--base``, ``--alpha`` and ``--weighting`` (calibrated on the corpus tasks before its split
cutoff).

``gate`` prints the :class:`~adra.context.plan_gate.models.GateDecision` of a plan (rules: a
JSON list of ``GateRule``; orders: a JSON list of ``StandingOrder``, default none) and exits
0 when it is approved, 2 when it is blocked and 1 on invalid input; ``--approved-out``
writes the :class:`~adra.context.plan_gate.models.ApprovedPlan` that ``check-call`` reads.
Rules that no predicate expresses go to the verifier model of the ``critic`` role; without
one they are reported as not checked by a verifier.

``check-call`` prints the :class:`~adra.context.plan_gate.models.ConformanceDecision` of one
tool call against an approved plan (``--history``: the calls already made, for the sequence
rules) and exits 0 when it is allowed, 2 when it is denied and 1 on invalid input.

Each value is a JSON file or the JSON itself. ``evaluate`` runs the arms on the corpus tasks
and plan-gate scenarios, writes the results JSON and its markdown summary next to it (same
name, ``.md``), prints each arm that did not run with the reason, each declared criterion
as met or not met, and the wall time. Settings, including the embedding model, its cache
directory and the chat models, are read once from the environment and ``.env``
(:func:`~adra.context.settings.load_context_settings`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_SELECT_ARM = "hybrid+scope"
CONFORMAL_METHOD = "conformal"


def add_parser(sub: Any) -> None:
    """Add the ``context`` command and its subcommands to ``sub``."""
    context = sub.add_parser("context", help="context assembly: select rules, gate a plan, "
                                             "check a tool call, or evaluate methods")
    actions = context.add_subparsers(dest="context_cmd", required=True)

    select = actions.add_parser("select", help="assemble the rules for one query")
    select.add_argument("--query", required=True,
                        help="a JSON file holding a ContextQuery, or the JSON itself")
    select.add_argument("--method", default=DEFAULT_SELECT_ARM,
                        help=f"an arm name or 'conformal' (default: {DEFAULT_SELECT_ARM})")
    select.add_argument("--corpus", help="a corpus folder (default: the bundled synthetic "
                                         "corpus); a folder with only rules.jsonl works too")
    select.add_argument("--depth", type=int, help="candidates kept per component (default: "
                                                  "the arm's)")
    select.add_argument("--k", type=int, help="take at most k ranked units after the "
                                              "mandatory set (not for conformal)")
    select.add_argument("--base", choices=("hybrid", "bm25", "scope_table", "static_set"),
                        help="conformal only: the base scorer (default: hybrid)")
    select.add_argument("--alpha", type=float,
                        help="conformal only: the target risk, 0 < alpha < 1 (default 0.1)")
    select.add_argument("--weighting", choices=("none", "recency", "window"),
                        help="conformal only: how calibration tasks count (default: none)")

    gate = actions.add_parser("gate", help="approve or block a typed plan before any call")
    gate.add_argument("--plan", required=True, help="a Plan (JSON file or JSON)")
    gate.add_argument("--rules", required=True, help="a JSON list of GateRule")
    gate.add_argument("--orders", help="a JSON list of StandingOrder (default: none)")
    gate.add_argument("--approved-out", help="write the ApprovedPlan here when approved")

    check = actions.add_parser("check-call", help="check one tool call against an approved "
                                                  "plan")
    check.add_argument("--plan", required=True, help="an ApprovedPlan (JSON file or JSON)")
    check.add_argument("--call", required=True, help="a ToolCall (JSON file or JSON)")
    check.add_argument("--history", help="a JSON list of the ToolCall already made")

    evaluate = actions.add_parser("evaluate", help="run the evaluation harness")
    evaluate.add_argument("--out", required=True,
                          help="the results JSON to write (the summary goes next to it)")
    evaluate.add_argument("--arms", help="comma-separated arm names (default: every arm; a "
                                         "model-backed arm without a model is reported as "
                                         "not run)")
    evaluate.add_argument("--corpus", help="a corpus folder with tasks (default: bundled)")
    evaluate.add_argument("--seed", type=int, default=17)
    evaluate.add_argument("--resamples", type=int, default=2000)
    evaluate.add_argument("--tasks", type=int, help="evaluate at most this many tasks, spread "
                                                    "evenly over time")
    evaluate.add_argument("--name", help="the results name (default: the file name)")
    evaluate.add_argument("--reference", help="the arm whose mean tokens@4000 set the "
                                              "matched-token target")


def _load(folder: str | None):
    from adra.context.corpus import MANIFEST_FILE, load_corpus, load_rules

    if folder is None:
        return load_corpus()
    path = Path(folder)
    return load_corpus(path) if (path / MANIFEST_FILE).is_file() else load_rules(path)


def _text(value: str) -> str:
    """A JSON document given inline (it starts with ``{`` or ``[``) or as a file path."""
    stripped = value.lstrip()
    if stripped.startswith(("{", "[")):
        return value
    return Path(value).read_text(encoding="utf-8")


def _query(value: str):
    from adra.context.models import ContextQuery

    return ContextQuery.model_validate_json(_text(value))


def _method(args: argparse.Namespace):
    """The MethodSpec of ``--method`` with the overrides; ValueError when they do not fit."""
    from adra.context.evaluate import ARMS, CONFORMAL_ARMS, EVAL_DEPTH
    from adra.context.models import ConformalParams, MethodSpec

    conformal_options = {key: value for key, value in (
        ("base", args.base), ("alpha", args.alpha), ("weighting", args.weighting))
        if value is not None}
    if args.method == CONFORMAL_METHOD:
        spec = MethodSpec(name="conformal", scope_layer=True, depth=EVAL_DEPTH,
                          conformal=ConformalParams(**conformal_options))
    elif args.method in CONFORMAL_ARMS:
        spec = CONFORMAL_ARMS[args.method]
        if conformal_options:
            params = ConformalParams(**{**spec.conformal.model_dump(), **conformal_options})
            spec = MethodSpec.model_validate({**spec.model_dump(),
                                              "conformal": params.model_dump()})
    elif args.method in ARMS:
        if conformal_options:
            raise ValueError(f"--{', --'.join(conformal_options)} apply only to the conformal "
                             f"method, not to {args.method}")
        spec = ARMS[args.method]
    else:
        known = [*ARMS, CONFORMAL_METHOD, *CONFORMAL_ARMS]
        raise ValueError(f"unknown method {args.method!r}; methods: {', '.join(known)}")
    changes = {key: value for key, value in (("depth", args.depth), ("k", args.k))
               if value is not None}
    if changes:
        spec = MethodSpec.model_validate({**spec.model_dump(), **changes})
    return spec


def _select(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from adra.context.conformal import CalibrationTooSmall
    from adra.context.corpus import CorpusError
    from adra.context.embeddings import ContextExtraMissing
    from adra.context.selection import select
    from adra.context.settings import load_context_settings

    try:
        query = _query(args.query)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"invalid query: {exc}", file=sys.stderr)
        return 1
    try:
        spec = _method(args)
    except (ValidationError, ValueError) as exc:
        print(f"invalid method: {exc}", file=sys.stderr)
        return 1
    try:
        corpus = _load(args.corpus)
        settings = load_context_settings()
        for note in settings.notes:
            print(f"note: {note}", file=sys.stderr)
        selection = select(query, corpus, spec, settings)
    except (CorpusError, ContextExtraMissing, CalibrationTooSmall) as exc:
        print(f"cannot select: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"cannot select: {exc}", file=sys.stderr)
        return 1
    print(selection.model_dump_json(indent=2))
    print(f"{selection.status}: {selection.reason}", file=sys.stderr)
    return 0 if selection.status == "selected" else 2


def _read(value: str, model: Any, label: str) -> Any:
    """Validate ``value`` (file or JSON) as ``model``; ValueError names ``label``."""
    from pydantic import ValidationError

    try:
        return model.model_validate_json(_text(value))
    except (OSError, ValidationError, ValueError) as exc:
        raise ValueError(f"invalid {label}: {exc}") from exc


def _read_list(value: str | None, model: Any, label: str) -> tuple:
    from pydantic import TypeAdapter, ValidationError

    if value is None:
        return ()
    try:
        return tuple(TypeAdapter(list[model]).validate_json(_text(value)))
    except (OSError, ValidationError, ValueError) as exc:
        raise ValueError(f"invalid {label}: {exc}") from exc


def _gate(args: argparse.Namespace) -> int:
    from adra.context.plan_gate import GateRule, Plan, StandingOrder, approve, gate
    from adra.context.settings import load_context_settings

    try:
        plan = _read(args.plan, Plan, "plan")
        rules = _read_list(args.rules, GateRule, "rules")
        orders = _read_list(args.orders, StandingOrder, "standing orders")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    model = None
    if any(rule.check is None for rule in rules):
        settings = load_context_settings()
        model, origin = settings._role_model("critic", None, "plan verification")
        if model is None:
            print(f"note: rules without a predicate are not checked by a verifier: {origin}",
                  file=sys.stderr)
    decision = gate(plan, rules, orders, model=model)
    print(decision.model_dump_json(indent=2))
    print(f"{decision.status}: {decision.reason}", file=sys.stderr)
    if decision.status != "approved":
        return 2
    if args.approved_out:
        approved = approve(plan, rules, decision)
        out = Path(args.approved_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(approved.model_dump_json(indent=2) + "\n", encoding="utf-8",
                       newline="\n")
    return 0


def _check_call(args: argparse.Namespace) -> int:
    from adra.context.plan_gate import ApprovedPlan, ToolCall, check_call

    try:
        approved = _read(args.plan, ApprovedPlan, "approved plan")
        call = _read(args.call, ToolCall, "tool call")
        history = _read_list(args.history, ToolCall, "call history")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    decision = check_call(approved, call, history)
    print(decision.model_dump_json(indent=2))
    print(f"{decision.status}: {decision.reason}", file=sys.stderr)
    return 0 if decision.status == "allow" else 2


def _evaluate(args: argparse.Namespace) -> int:
    from adra.context.corpus import CorpusError
    from adra.context.embeddings import ContextExtraMissing
    from adra.context.evaluate import (
        GATE_ARMS,
        default_arms,
        evaluate,
        render_summary,
        resolve_arms,
    )
    from adra.context.plan_gate.scenarios import load_scenarios
    from adra.context.settings import load_context_settings

    started = time.perf_counter()
    try:
        settings = load_context_settings()
        names = [n.strip() for n in args.arms.split(",") if n.strip()] if args.arms else \
            list(default_arms(settings))
        names = resolve_arms(names)
        corpus = _load(args.corpus)
        scenarios = load_scenarios(args.corpus) if any(n in GATE_ARMS for n in names) \
            else None
    except (ValueError, CorpusError) as exc:
        print(f"cannot evaluate: {exc}", file=sys.stderr)
        return 1
    for note in settings.notes:
        print(f"note: {note}", file=sys.stderr)
    out = Path(args.out)

    def progress(done: int, total: int) -> None:
        if done % 50 == 0 or done == total:
            print(f"  {done}/{total} tasks", file=sys.stderr, flush=True)

    try:
        results = evaluate(corpus, names, settings, seed=args.seed, resamples=args.resamples,
                           max_tasks=args.tasks, name=args.name or out.stem,
                           matched_reference=args.reference, progress=progress,
                           scenarios=scenarios)
    except (ValueError, ContextExtraMissing) as exc:
        print(f"cannot evaluate: {exc}", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    summary = out.with_suffix(".md")
    summary.write_text(render_summary(results), encoding="utf-8", newline="\n")
    wall = time.perf_counter() - started
    print(f"wrote {out} and {summary.name}")
    print(f"arms: {', '.join(names)}")
    print(f"model components ran: {results['llm_components']['ran']}")
    for arm in (results.get("gate") or {}).get("arms", []):
        if not arm["ran"]:
            print(f"{arm['name']}: not run ({arm['reason']})")
    for item in results.get("criteria", []):
        print(f"criterion {item['name']}: {item['status']}")
    timing = (results.get("run_info") or {}).get("check_call")
    if timing:
        print(f"check_call: {timing['mean_us']} microseconds per call ({timing['calls']} "
              "calls)")
    print(f"wall time: {wall:.1f} s")
    return 0


def run(args: argparse.Namespace) -> int:
    if args.context_cmd == "select":
        return _select(args)
    if args.context_cmd == "gate":
        return _gate(args)
    if args.context_cmd == "check-call":
        return _check_call(args)
    return _evaluate(args)


__all__ = ["add_parser", "run"]
