# API: the run API

The run API lets an application start an ADRA run, follow it event by event, cancel it and re-open it later from its
record. It is an in-process Python API, not a network service. This folder holds no code: the API is served by the
module `adra/run.py` of the `adra` package, and the events it emits are the contract `adra-run` 1.2.0, owned by
`adra/events.py`. The full reference is [../docs/run-api.md](../docs/run-api.md).

## Entry points

| Call | Returns | Use |
|---|---|---|
| `await start_run(skill, intake=None, *, settings, source, on_event, model, run_id, start=True)` | `RunHandle` | from async code; the run executes on its own thread |
| `start_run_sync(...)` (same arguments) | `RunHandle` | from sync code; `start=False` returns a queued handle |
| `run_skill(...)` (same arguments, plus `timeout`) | `RunResult` | run to the end; a failure is a result with `status == "failed"` |
| `RunStore(root).start(skill, intake, settings=...)` | `RunHandle` | start a run whose record lives in `root` |

A handle streams the events (`handle.events()`), waits for the result (`handle.wait()`) and cancels the run.
`RunStore(root)` lists the records of a folder and re-opens one by its id.

## Start it

Install the package (`pip install adra`) and start a run on the offline emulator, which needs no key and no network:

```python
import asyncio

from adra import PullRequestSource, RunStore, Settings, start_run


async def main() -> None:
    settings = Settings(runs_dir="runs")          # provider "mock": offline
    handle = await start_run(
        "code_review", settings=settings,
        source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    async for event in handle.events():
        print(f"{event.seq:>3} {event.type}")
    result = await handle.wait()
    print(result.status, result.reason)
    print(RunStore("runs").open(handle.id).summary.sealed)


asyncio.run(main())
```

The same run from a terminal, one JSON line per event:

```bash
python -m adra run code_review --emulator-pr 101 --events --runs-dir runs
python -m adra runs list --runs-dir runs
python -m adra runs show <run_id> --runs-dir runs
```

Exit codes: 0 accepted, 2 escalated, 1 failed, 130 cancelled.

## Contract and tests

- Schema: `docs/contracts/adra-run.schema.json`, with one example per event type under `docs/contracts/examples/`;
  `python scripts/export_run_schema.py --check` exits 1 when either is stale.
- Tests: `tests/test_events_contract.py` (the producer) and `tests/test_run_api.py` (the API).
- Catalog row: [../docs/contracts/catalog.md](../docs/contracts/catalog.md).
