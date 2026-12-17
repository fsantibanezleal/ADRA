"""``python -m adra``: drive the run API from a terminal.

    python -m adra run code_review --emulator-pr 101 --events
    python -m adra run improve --intake intake.json --runs-dir runs
    python -m adra runs list
    python -m adra runs show <run_id>
    python -m adra version

``run`` streams the run's events (``--events`` prints each one as a JSON line), writes
the record under ``--runs-dir`` and exits 0 when accepted, 2 when escalated, 1 when
failed and 130 when cancelled (Ctrl+C cancels the run, which ends with
``run.cancelled``). Settings come from the environment and ``.env``
(:func:`adra.load_settings`); offline by default.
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
    run.add_argument("skill", help="code_review | pr_eval | experiment | improve | document | decide")
    run.add_argument("--intake", help="path to a JSON intake file")
    run.add_argument("--emulator-pr", type=int, help="take the intake from an emulator PR")
    run.add_argument("--ci-command", help="exact CI command to reproduce (with a PR source)")
    run.add_argument("--runs-dir", help="where the record is written (default: runs)")
    run.add_argument("--events", action="store_true", help="print every event as a JSON line")
    run.add_argument("--external", action="store_true",
                     help="allow tools and connectors to call out (default: read-only)")

    runs = sub.add_parser("runs", help="list or show recorded runs")
    runs.add_argument("action", choices=["list", "show"])
    runs.add_argument("run_id", nargs="?")
    runs.add_argument("--runs-dir", default="runs")

    sub.add_parser("version", help="print the engine and contract versions")
    return p


def _run(args: argparse.Namespace) -> int:
    overrides = {"allow_external_calls": True} if args.external else {}
    if args.runs_dir:
        overrides["runs_dir"] = Path(args.runs_dir)
    settings = load_settings(**overrides)
    intake = json.loads(Path(args.intake).read_text(encoding="utf-8")) if args.intake else None
    source = None
    if args.emulator_pr is not None:
        source = PullRequestSource(number=args.emulator_pr, binding={"provider": "emulator"},
                                   ci_command=args.ci_command)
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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "version":
        print(f"adra {resolve_version()}  contract adra-run {CONTRACT_VERSION}")
        return 0
    if args.cmd == "runs":
        store = RunStore(args.runs_dir)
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
