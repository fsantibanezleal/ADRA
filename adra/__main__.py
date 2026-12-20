"""``python -m adra``: drive the run API from a terminal.

    python -m adra run code_review --emulator-pr 101 --events
    python -m adra run code_review --emulator-pr 101 --pack path/to/pack
    python -m adra run improve --intake intake.json --runs-dir runs
    python -m adra run <playbook> --intake intake.json --playbooks path/to/playbooks
    python -m adra run code_review --emulator-pr 101 --emulator-revision 2 --re-review <run_id>
    python -m adra run experiment --intake intake.json --data emulator
    python -m adra run production_health --data emulator
    python -m adra publish <run_id> --to path/to/wiki [--plan-only]
    python -m adra runs list
    python -m adra runs show <run_id>
    python -m adra runs compare <run_a> <run_b>
    python -m adra models [--provider anthropic] [--live]
    python -m adra context select --query query.json [--method hybrid+scope]
    python -m adra context select --query query.json --method conformal [--alpha 0.1]
    python -m adra context gate --plan plan.json --rules rules.json [--orders orders.json]
    python -m adra context check-call --plan approved.json --call call.json
    python -m adra context evaluate --out docs/results/context/<name>.json [--arms a,b]
    python -m adra version

``run`` streams the run's events (``--events`` prints each one as a JSON line), writes
the record under ``--runs-dir`` and exits 0 when accepted, 2 when escalated, 1 when
failed and 130 when cancelled (Ctrl+C cancels the run, which ends with
``run.cancelled``). ``--pack`` (repeatable, in order) adds a rules pack and
``--playbooks`` a playbook directory. ``--emulator-revision`` takes the emulator PR at a
later revision and ``--re-review`` compares the review with a stored one (resolved, still
open, new). ``--data`` sets the DataProvider of the data skills (``emulator`` or a JSON
binding file). ``publish`` prints the read-only plan of a stored run's page set against a
local wiki folder and, without ``--plan-only``, publishes it there (pages, assets and the
``.order`` entries the set owns). Settings come from the environment and ``.env``
(:func:`adra.load_settings`); offline by default. ``runs compare`` prints the judge's
comparison of two stored runs as JSON; ``models`` prints the model catalog as JSON (a
live listing only with ``--live`` and a configured key). ``context select`` prints the rules
assembled for one query (exit 0 selected, 2 failed closed, 1 invalid), ``context gate``
approves or blocks a typed plan (0 approved, 2 blocked, 1 invalid), ``context check-call``
checks one tool call against an approved plan (0 allowed, 2 denied, 1 invalid) and
``context evaluate`` runs the context-assembly harness (:mod:`adra.context.cli`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from adra._version import resolve_version
from adra.config import load_settings
from adra.events import CONTRACT_VERSION, RunEvent
from adra.run import PullRequestSource, RunStore, start_run_sync

EXIT_CODES = {"accepted": 0, "escalated": 2, "failed": 1, "cancelled": 130}


def _line(event: RunEvent) -> str:
    return event.model_dump_json()


def _brief(event: RunEvent) -> str:
    p = event.payload
    detail = ""
    if event.type in ("node.started", "node.finished"):
        detail = p.node + (f" {p.outcome} {p.duration_ms:.0f} ms" if event.type == "node.finished"
                           else "")
    elif event.type == "tool.result":
        detail = f"{p.name} ran={p.ran} findings={len(p.findings)}"
    elif event.type == "critic.verdict":
        detail = f"clean={p.clean} blocking={[f.rubric_id or f.category for f in p.blocking]}"
    elif event.type in ("run.decided", "run.failed", "run.cancelled"):
        detail = getattr(p, "status", "") or getattr(p, "error_type", "") or "cancelled"
    return f"[{event.seq:>3}] {event.type:<15} {detail}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m adra", description="ADRA run API")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run a skill and stream its events")
    run.add_argument("skill", help="code_review | pr_eval | experiment | improve | document | "
                                   "decide | data_validation | production_health | "
                                   "cost_review | a registered skill or playbook")
    run.add_argument("--intake", help="path to a JSON intake file")
    run.add_argument("--emulator-pr", type=int, help="take the intake from an emulator PR")
    run.add_argument("--ci-command", help="exact CI command to reproduce (with a PR source)")
    run.add_argument("--runs-dir", help="where the record is written (default: runs)")
    run.add_argument("--events", action="store_true", help="print every event as a JSON line")
    run.add_argument("--external", action="store_true",
                     help="allow tools and connectors to call out (default: read-only)")
    run.add_argument("--pack", action="append", default=[],
                     help="a rules pack directory (repeatable; a later pack wins by id)")
    run.add_argument("--playbooks", action="append", default=[],
                     help="a directory of playbooks (repeatable)")
    run.add_argument("--emulator-revision", type=int,
                     help="with --emulator-pr: the PR at this revision (the author's push)")
    run.add_argument("--re-review", metavar="RUN_ID",
                     help="with a PR source: compare against this stored review of the PR")
    run.add_argument("--data", metavar="DATA",
                     help="the DataProvider: 'emulator' (the seeded offline warehouse) or a "
                          "JSON file holding a data binding")

    publish = sub.add_parser("publish", help="plan (and publish) a run's page set")
    publish.add_argument("run_id")
    publish.add_argument("--to", required=True,
                         help="the folder of a local wiki the page set is published into")
    publish.add_argument("--plan-only", action="store_true",
                         help="print the read-only plan and write nothing")
    publish.add_argument("--runs-dir", default="runs")

    runs = sub.add_parser("runs", help="list, show or compare recorded runs")
    runs.add_argument("action", choices=["list", "show", "compare"])
    runs.add_argument("run_id", nargs="?")
    runs.add_argument("other_run_id", nargs="?")
    runs.add_argument("--runs-dir", default="runs")

    models = sub.add_parser("models", help="print the model catalog as JSON")
    models.add_argument("--provider", help="only this provider's models")
    models.add_argument("--live", action="store_true",
                        help="also read the provider's live listing (needs a key)")

    sub.add_parser("version", help="print the engine and contract versions")

    from adra.context.cli import add_parser as add_context_parser

    add_context_parser(sub)
    return p


def _models(args: argparse.Namespace) -> int:
    from adra.catalog import list_models

    catalog = list_models(load_settings(), provider=args.provider, live=args.live)
    print(catalog.model_dump_json(indent=2))
    return 0


def _run(args: argparse.Namespace) -> int:
    overrides: dict = {"allow_external_calls": True} if args.external else {}
    if args.runs_dir:
        overrides["runs_dir"] = Path(args.runs_dir)
    if args.pack:
        overrides["rules_packs"] = [Path(p) for p in args.pack]
    if args.playbooks:
        overrides["playbook_dirs"] = [Path(p) for p in args.playbooks]
    if args.data:
        overrides["data_provider"] = _data_provider(args.data)
    settings = load_settings(**overrides)
    intake = json.loads(Path(args.intake).read_text(encoding="utf-8")) if args.intake else None
    source = None
    if args.emulator_pr is not None:
        binding: dict = {"provider": "emulator"}
        if args.emulator_revision is not None:
            binding["revision"] = args.emulator_revision
        source = PullRequestSource(number=args.emulator_pr, binding=binding,
                                   ci_command=args.ci_command, re_review_of=args.re_review)
    elif args.emulator_revision is not None or args.re_review:
        print("--emulator-revision and --re-review need a PR source (--emulator-pr)",
              file=sys.stderr)
        return 1
    elif args.ci_command:
        intake = {**(intake or {}), "ci_command": args.ci_command}

    def sink(event: RunEvent) -> None:
        print(_line(event) if args.events else _brief(event), flush=True)

    handle = start_run_sync(args.skill, intake, settings=settings, source=source,
                            on_event=sink, start=False)
    print(f"run {handle.id}  record: {handle.record_path.name}", file=sys.stderr)
    handle.start()
    try:
        result = handle.result()
    except KeyboardInterrupt:
        handle.cancel()
        result = handle.result()
    for name, body in result.artifacts.items():
        print(f"\n===== {name} =====\n{body}", file=sys.stderr)
    if result.error is not None:
        print(f"\nerror: {result.error.error_type}: {result.error.message}", file=sys.stderr)
    print(f"\nstatus: {result.status}  {result.reason}", file=sys.stderr)
    return EXIT_CODES[result.status]


def _data_provider(value: str):
    """``--data``: the emulator's warehouse, or a data binding read from a JSON file."""
    if value == "emulator":
        from adra.connectors.emulator import EmulatorData

        return EmulatorData()
    binding = json.loads(Path(value).read_text(encoding="utf-8"))
    if not isinstance(binding, dict):
        raise SystemExit(f"--data {value}: the file must hold one JSON object (a binding)")
    return binding


def _publish(args: argparse.Namespace) -> int:
    """Plan a stored run's page set against a local folder; publish unless --plan-only."""
    from adra.publish import LocalFilesystemPublisher, page_set_of, plan_summary

    try:
        page_set = page_set_of(RunStore(args.runs_dir), args.run_id)
    except (KeyError, ValueError) as exc:
        print(f"cannot publish: {exc}", file=sys.stderr)
        return 1
    publisher = LocalFilesystemPublisher(Path(args.to))
    plan = publisher.plan(page_set)
    print(plan_summary(plan))
    if args.plan_only:
        return 0
    result = publisher.publish(plan)
    print(f"\npublished {len(result.written)} item(s) to {args.to}")
    for action in result.written:
        print(f"  {action.action:<9} {action.kind:<6} {action.path}")
    for change in result.order:
        print(f"  .order {change.folder or '(root)'}: added {change.added}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "version":
        print(f"adra {resolve_version()}  contract adra-run {CONTRACT_VERSION}")
        return 0
    if args.cmd == "models":
        return _models(args)
    if args.cmd == "publish":
        return _publish(args)
    if args.cmd == "context":
        from adra.context.cli import run as run_context

        return run_context(args)
    if args.cmd == "runs":
        store = RunStore(args.runs_dir)
        if args.action == "compare":
            if not (args.run_id and args.other_run_id):
                print("runs compare <run_a> <run_b>: pass two run ids", file=sys.stderr)
                return 1
            try:
                comparison = store.compare(args.run_id, args.other_run_id,
                                           settings=load_settings())
            except (KeyError, ValueError) as exc:
                print(f"cannot compare: {exc}", file=sys.stderr)
                return 1
            print(json.dumps(comparison.to_dict(), indent=2, sort_keys=True))
            return 0
        if args.action == "list":
            for s in store.list():
                print(f"{s.run_id}  {s.skill:<12} {s.status:<10} events={s.events} "
                      f"sealed={s.sealed} verified={s.verified}")
            return 0
        if not args.run_id:
            print("runs show <run_id>: pass a run id (see `runs list`)", file=sys.stderr)
            return 1
        try:
            stored = store.open(args.run_id)
        except KeyError:
            print(f"no record for run {args.run_id!r} in {args.runs_dir}", file=sys.stderr)
            return 1
        print(stored.summary.model_dump_json(indent=2))
        for event in stored.snapshot():
            print(_brief(event))
        return 0
    return _run(args)


if __name__ == "__main__":
    raise SystemExit(main())
