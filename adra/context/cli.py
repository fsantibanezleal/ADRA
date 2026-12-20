"""``python -m adra context``: select the rules of one query, or evaluate the methods.

    python -m adra context select --query query.json [--method hybrid+scope]
    python -m adra context select --query '{"task": "...", "budget_tokens": 4000}' --method bm25+scope
    python -m adra context evaluate --out docs/results/context/<name>.json [--arms a,b,...]

``select`` prints the :class:`~adra.context.models.ContextSelection` as JSON and exits 0 when
the rules were selected, 2 when the selection failed closed (the pinned rules alone exceed
the budget) and 1 when the query or the corpus is invalid or a component is missing.
``--method`` takes an arm name of the harness (``scope_table``, ``static_set``, ``bm25``,
``hybrid``, each with ``+scope`` for the scope decision table as the mandatory layer, and
the ablations such as ``hybrid+scope-no_dense``).

``evaluate`` runs the arms on the corpus tasks, writes the results JSON and its markdown
summary next to it (same name, ``.md``), and prints the wall time. Settings, including the
embedding model and its cache directory, are read once from the environment and ``.env``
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


def add_parser(sub: Any) -> None:
    """Add the ``context`` command and its two subcommands to ``sub``."""
    context = sub.add_parser("context", help="context assembly: select rules or evaluate methods")
    actions = context.add_subparsers(dest="context_cmd", required=True)

    select = actions.add_parser("select", help="assemble the rules for one query")
    select.add_argument("--query", required=True,
                        help="a JSON file holding a ContextQuery, or the JSON itself")
    select.add_argument("--method", default=DEFAULT_SELECT_ARM,
                        help=f"an arm name (default: {DEFAULT_SELECT_ARM})")
    select.add_argument("--corpus", help="a corpus folder (default: the bundled synthetic "
                                         "corpus); a folder with only rules.jsonl works too")
    select.add_argument("--depth", type=int, help="candidates kept per component (default: "
                                                  "the arm's)")
    select.add_argument("--k", type=int, help="take at most k ranked units after the "
                                              "mandatory set")

    evaluate = actions.add_parser("evaluate", help="run the evaluation harness")
    evaluate.add_argument("--out", required=True,
                          help="the results JSON to write (the summary goes next to it)")
    evaluate.add_argument("--arms", help="comma-separated arm names (default: every arm that "
                                         "can run with the configured models)")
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


def _query(value: str):
    from adra.context.models import ContextQuery

    text = value if value.lstrip().startswith("{") else Path(value).read_text(encoding="utf-8")
    return ContextQuery.model_validate_json(text)


def _select(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from adra.context.corpus import CorpusError
    from adra.context.embeddings import ContextExtraMissing
    from adra.context.evaluate import ARMS
    from adra.context.selection import select
    from adra.context.settings import load_context_settings

    try:
        query = _query(args.query)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"invalid query: {exc}", file=sys.stderr)
        return 1
    if args.method not in ARMS:
        print(f"unknown method {args.method!r}; arms: {', '.join(ARMS)}", file=sys.stderr)
        return 1
    spec = ARMS[args.method]
    changes = {key: value for key, value in (("depth", args.depth), ("k", args.k))
               if value is not None}
    if changes:
        spec = spec.model_copy(update=changes)
    try:
        corpus = _load(args.corpus)
        settings = load_context_settings()
        for note in settings.notes:
            print(f"note: {note}", file=sys.stderr)
        selection = select(query, corpus, spec, settings)
    except (CorpusError, ContextExtraMissing) as exc:
        print(f"cannot select: {exc}", file=sys.stderr)
        return 1
    print(selection.model_dump_json(indent=2))
    print(f"{selection.status}: {selection.reason}", file=sys.stderr)
    return 0 if selection.status == "selected" else 2


def _evaluate(args: argparse.Namespace) -> int:
    from adra.context.corpus import CorpusError
    from adra.context.embeddings import ContextExtraMissing
    from adra.context.evaluate import default_arms, evaluate, render_summary, resolve_arms
    from adra.context.settings import load_context_settings

    started = time.perf_counter()
    try:
        settings = load_context_settings()
        names = [n.strip() for n in args.arms.split(",") if n.strip()] if args.arms else \
            list(default_arms(settings))
        names = resolve_arms(names)
        corpus = _load(args.corpus)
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
                           matched_reference=args.reference, progress=progress)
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
    print(f"wall time: {wall:.1f} s")
    return 0


def run(args: argparse.Namespace) -> int:
    if args.context_cmd == "select":
        return _select(args)
    return _evaluate(args)


__all__ = ["add_parser", "run"]
