"""I-03: the run handle (id, status, cancel, wait, events, record_path), the run store,
incremental records, cancellation, failure, and the entry points rebuilt on the handle."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import textwrap
import time

import pytest
from _helpers import (
    REPO_ROOT,
    BlockingModel,
    RaisingModel,
    make_settings,
    pid_alive,
    read_record,
    wait_until,
)

from adra.config import Limits


def _types(events: list) -> list[str]:
    return [ev.type for ev in events]


def _node_pairs(events: list) -> list[tuple[str, str]]:
    return [(ev.type, ev.payload.node) for ev in events if ev.type.startswith("node.")]


def test_async_start_run_streams_and_waits(tmp_path) -> None:
    from adra.run import start_run

    async def main():
        handle = await start_run("improve", {"context": "remove a dead test file"},
                                 settings=make_settings(tmp_path))
        seen = [ev async for ev in handle.events()]
        result = await handle.wait()
        return handle, seen, result

    handle, seen, result = asyncio.run(main())
    assert result.status == "accepted" and handle.status == "accepted"
    assert result.run_id == handle.id and result.record_path == handle.record_path
    assert handle.record_path.exists() and handle.record_path.suffix == ".jsonl"
    assert seen[0].type == "run.started" and seen[-1].type == "run.decided"
    pairs = _node_pairs(seen)
    for node in ("plan", "ground", "generate", "critic", "finalize"):
        assert ("node.started", node) in pairs and ("node.finished", node) in pairs
    # every node.started is closed by its node.finished before the next node starts
    open_node = None
    for kind, node in pairs:
        if kind == "node.started":
            assert open_node is None
            open_node = node
        else:
            assert open_node == node
            open_node = None
    assert "tool.result" in _types(seen) and "critic.verdict" in _types(seen)
    assert result.state is not None and "proposal.md" in result.artifacts


def test_status_moves_from_queued_to_terminal(tmp_path) -> None:
    from adra.run import start_run_sync

    handle = start_run_sync("decide", {"problem": "p", "routes": ["a", "b"]},
                            settings=make_settings(tmp_path), start=False)
    assert handle.status == "queued" and not handle.record_path.exists()
    handle.start()
    result = handle.result(timeout=30)
    assert result.status in ("accepted", "escalated") and handle.done


def test_sync_wrapper_returns_state_and_record(tmp_path) -> None:
    from adra.run import run_skill

    result = run_skill("experiment", {"slug": "exp", "probes": [
        {"sql": "SELECT 1", "fixture": {"rows": [["1"]]}}]}, settings=make_settings(tmp_path))
    assert result.status == "accepted"
    assert result.record is not None and result.record.final_decision == "accepted"
    assert (tmp_path / "runs" / f"{result.run_id}.json").exists()


def test_orchestrator_run_is_rebuilt_on_the_handle(tmp_path) -> None:
    from adra import Orchestrator

    state, record = Orchestrator(make_settings(tmp_path)).run("improve", {"context": "x"})
    assert state.decision == "accepted"
    record_file = tmp_path / "runs" / f"{record.run_id}.jsonl"
    events, _, seal, _ = read_record(record_file)
    assert events[-1]["type"] == "run.decided" and seal is not None


def test_orchestrator_run_reraises_a_failure(tmp_path) -> None:
    from adra import Orchestrator

    with pytest.raises(RuntimeError, match="boom"):
        Orchestrator(make_settings(tmp_path), model=RaisingModel("improve")).run(
            "improve", {"context": "x"})


def test_console_script_runs_through_the_handle(tmp_path, monkeypatch, capsys) -> None:
    from cli.__main__ import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ADRA_PROVIDER", "mock")  # offline whatever keys the machine holds
    code = main(["emu", "review", "101", "--skill", "code_review"])
    assert code == 2
    records = list((tmp_path / "runs").glob("*.jsonl"))
    assert len(records) == 1
    events, _, seal, _ = read_record(records[0])
    assert events[-1]["type"] == "run.decided" and seal is not None
    assert "decision: escalate" in capsys.readouterr().out


def test_module_cli_streams_events(tmp_path, capsys, monkeypatch) -> None:
    from adra.__main__ import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ADRA_PROVIDER", "mock")
    code = main(["run", "code_review", "--emulator-pr", "101",
                 "--runs-dir", str(tmp_path / "runs"), "--events"])
    assert code == 2
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("{")]
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0]["type"] == "run.started" and parsed[-1]["type"] == "run.decided"
    assert [p["seq"] for p in parsed] == list(range(1, len(parsed) + 1))


def test_unknown_skill_is_refused_before_a_handle_exists(tmp_path) -> None:
    from adra.run import start_run_sync

    with pytest.raises(ValueError, match="unknown skill"):
        start_run_sync("nope", {}, settings=make_settings(tmp_path))


def test_failure_ends_with_run_failed(tmp_path) -> None:
    from adra.run import start_run_sync

    handle = start_run_sync("improve", {"context": "x"}, settings=make_settings(tmp_path),
                            model=RaisingModel("improve", "boom: model down"))
    result = handle.result(timeout=30)
    assert result.status == "failed" and handle.status == "failed"
    last = handle.snapshot()[-1]
    assert last.type == "run.failed"
    assert last.payload.error_type == "RuntimeError"
    assert "boom: model down" in last.payload.message
    assert last.payload.node == "generate"
    assert result.error is not None and result.error.error_type == "RuntimeError"
    assert isinstance(handle.exception, RuntimeError)


# --- sinks --------------------------------------------------------------------------


def test_raising_sink_is_recorded_once_and_the_run_finishes(tmp_path) -> None:
    from adra.run import run_skill

    calls = []

    def bad_sink(ev):
        calls.append(ev.seq)
        raise ValueError("sink exploded")

    result = run_skill("improve", {"context": "x"}, settings=make_settings(tmp_path),
                       on_event=bad_sink)
    assert result.status == "accepted"
    events, notes, seal, _ = read_record(result.record_path)
    assert [e["type"] for e in events].count("run.decided") == 1
    assert events[-1]["type"] == "run.decided"
    sink_notes = [n for n in notes if n["kind"] == "sink_error"]
    assert len(sink_notes) == 1 and "sink exploded" in sink_notes[0]["message"]
    assert len(calls) == len(events)  # the sink kept receiving every event
    summary = json.loads((tmp_path / "runs" / f"{result.run_id}.json").read_text("utf-8"))
    assert summary["sink_errors"] == {sink_notes[0]["sink"]: len(events)}
    assert seal is not None


def test_slow_sink_never_blocks_the_run(tmp_path) -> None:
    from adra.run import run_skill

    def slow_sink(ev):
        time.sleep(0.3)

    started = time.monotonic()
    result = run_skill("improve", {"context": "x"},
                       settings=make_settings(tmp_path, limits=Limits(sink_drain_timeout_s=0.5)),
                       on_event=slow_sink)
    elapsed = time.monotonic() - started
    events, notes, seal, _ = read_record(result.record_path)
    assert result.status == "accepted"
    assert elapsed < 0.3 * len(events)
    assert any(n["kind"] == "sink_timeout" for n in notes)
    assert seal is not None and events[-1]["type"] == "run.decided"


def test_async_sink_receives_every_event_in_order(tmp_path) -> None:
    from adra.run import start_run

    got: list[int] = []

    async def sink(ev):
        await asyncio.sleep(0)
        got.append(ev.seq)

    async def main():
        handle = await start_run("improve", {"context": "x"}, settings=make_settings(tmp_path),
                                 on_event=sink)
        await handle.wait()
        return handle

    handle = asyncio.run(main())
    assert got == [ev.seq for ev in handle.snapshot()]


# --- cancel ---------------------------------------------------------------------------


def test_cancel_before_start(tmp_path) -> None:
    from adra.run import start_run_sync

    handle = start_run_sync("improve", {"context": "x"}, settings=make_settings(tmp_path),
                            start=False)
    assert handle.cancel() == "cancelled"
    handle.start()  # a no-op once cancelled
    result = handle.result(timeout=10)
    assert result.status == "cancelled"
    snap = handle.snapshot()
    assert _types(snap) == ["run.cancelled"] and snap[0].seq == 1
    assert snap[0].payload.phase == "queued"
    _, _, seal, _ = read_record(handle.record_path)
    assert seal is not None and seal["events"] == 1


def test_cancel_during_a_long_tool_call_kills_the_child_tree(tmp_path) -> None:
    from adra.run import start_run_sync

    pid_file = tmp_path / "pids.txt"
    child = (
        "import subprocess, sys, time, pathlib\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(f'{{__import__(\"os\").getpid()}} "
        "{g.pid}')\n"
        "time.sleep(120)\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    handle = start_run_sync(
        "code_review",
        {"diff": "+++ b/x.py\n+x = 1\n", "ci_command": [sys.executable, "-c", child]},
        settings=make_settings(tmp_path, allow_external_calls=True, repo_path=repo))
    assert wait_until(lambda: pid_file.exists() and len(pid_file.read_text().split()) == 2)
    pids = [int(p) for p in pid_file.read_text().split()]
    assert all(pid_alive(p) for p in pids)
    started = time.monotonic()
    handle.cancel()
    result = handle.result(timeout=60)
    assert result.status == "cancelled", result.error
    assert time.monotonic() - started < 30
    snap = handle.snapshot()
    assert snap[-1].type == "run.cancelled" and snap[-1].payload.node == "ground"
    tool = [ev for ev in snap if ev.type == "tool.result" and ev.payload.name == "ci_command"]
    assert tool and tool[0].payload.reason == "cancelled" and tool[0].payload.command
    assert wait_until(lambda: not any(pid_alive(p) for p in pids), timeout=10)


def test_cancel_during_a_model_call(tmp_path) -> None:
    from adra.run import start_run_sync

    model = BlockingModel("improve")
    handle = start_run_sync("improve", {"context": "x"}, settings=make_settings(tmp_path),
                            model=model)
    assert model.entered.wait(20)
    assert handle.cancel() == "running"
    assert handle.cancel_requested
    model.release.set()
    result = handle.result(timeout=30)
    assert result.status == "cancelled"
    snap = handle.snapshot()
    assert "critic.verdict" not in _types(snap)
    assert snap[-1].type == "run.cancelled" and snap[-1].payload.node == "generate"
    finished = [ev for ev in snap if ev.type == "node.finished"]
    assert finished[-1].payload.node == "generate"
    assert finished[-1].payload.outcome == "cancelled"


def test_cancel_after_the_end_is_a_noop(tmp_path) -> None:
    from adra.run import start_run_sync

    handle = start_run_sync("improve", {"context": "x"}, settings=make_settings(tmp_path))
    result = handle.result(timeout=30)
    before = handle.record_path.read_bytes()
    count = len(handle.snapshot())
    assert handle.cancel() == result.status == "accepted"
    assert handle.record_path.read_bytes() == before and len(handle.snapshot()) == count


# --- the record -----------------------------------------------------------------------


def test_record_is_written_incrementally(tmp_path) -> None:
    from adra.run import start_run_sync

    model = BlockingModel("improve")
    handle = start_run_sync("improve", {"context": "x"}, settings=make_settings(tmp_path),
                            model=model)
    assert model.entered.wait(20)
    events, _, seal, _ = read_record(handle.record_path)
    assert seal is None
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    types = [e["type"] for e in events]
    assert types[0] == "run.started" and "tool.result" in types
    assert events[-1]["type"] == "node.started" and events[-1]["payload"]["node"] == "generate"
    model.release.set()
    handle.result(timeout=30)
    events, _, seal, raw = read_record(handle.record_path)
    body = raw[: raw.rstrip(b"\n").rfind(b"\n") + 1]
    assert seal is not None and seal["sha256"] == hashlib.sha256(body).hexdigest()


def test_crash_mid_run_keeps_every_event_up_to_the_crash(tmp_path) -> None:
    from adra.run import RunStore

    runs = tmp_path / "runs"
    script = tmp_path / "crash_run.py"
    script.write_text(textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(REPO_ROOT)!r})
        from pathlib import Path
        from adra import runtime
        from adra.config import Settings
        from adra.llm import MockChatModel
        from adra.run import run_skill

        class Crash(MockChatModel):
            def generate(self, system, user):
                if "[[ADRA-NODE:improve]]" in system:
                    print(runtime.current().last_seq, flush=True)
                    os._exit(3)
                return super().generate(system, user)

        run_skill("improve", {{"context": "x"}},
                  settings=Settings(runs_dir=Path({str(runs)!r})), model=Crash())
    """), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                          timeout=120, check=False)
    assert proc.returncode == 3, proc.stderr
    last_seq = int(proc.stdout.strip().splitlines()[-1])
    records = list(runs.glob("*.jsonl"))
    assert len(records) == 1
    events, _, seal, _ = read_record(records[0])
    assert seal is None
    assert [e["seq"] for e in events] == list(range(1, last_seq + 1))
    assert not any(e["type"] in ("run.decided", "run.failed", "run.cancelled") for e in events)
    stored = RunStore(runs).open(records[0].stem)
    assert stored.status == "failed" and stored.summary.interrupted
    assert not stored.summary.sealed


def test_run_store_lists_and_reopens_runs(tmp_path) -> None:
    from adra.run import RunStore

    store = RunStore(tmp_path / "runs")
    a = store.start("improve", {"context": "x"}, settings=make_settings(tmp_path))
    b = store.start("code_review", {"diff": "+ # Co-Authored-By: Claude\n"},
                    settings=make_settings(tmp_path))
    ra, rb = a.result(timeout=30), b.result(timeout=30)
    assert store.get(a.id) is a  # the live handle while this process holds it
    listed = {s.run_id: s for s in store.list()}
    assert listed[a.id].status == ra.status == "accepted"
    assert listed[b.id].status == rb.status == "escalated"
    assert all(s.sealed and s.verified for s in listed.values())

    reopened = RunStore(tmp_path / "runs").open(b.id)
    assert reopened.id == b.id and reopened.status == "escalated"
    assert reopened.record_path == b.record_path
    assert reopened.cancel() == "escalated"
    assert reopened.snapshot() == b.snapshot()

    async def replay():
        return [ev async for ev in reopened.events()], await reopened.wait()

    replayed, outcome = asyncio.run(replay())
    assert replayed == b.snapshot()
    assert outcome.status == "escalated" and "review.md" in outcome.artifacts
    with pytest.raises(KeyError):
        store.open("19990101-000000-abcdef")


def test_unicode_and_paths_survive_the_record(tmp_path) -> None:
    from adra.run import RunStore, run_skill

    text = ("caf\u00e9 \u4e2d\u6587 r\u00e9sum\u00e9 C:\\work\\repo\\src\\a.py "
            "/home/dev/repo/src/a.py")
    result = run_skill("improve", {"context": text}, settings=make_settings(tmp_path))
    started = RunStore(tmp_path / "runs").open(result.run_id).snapshot()[0]
    assert json.loads(started.payload.intake.text)["context"] == text
    assert "café 中文" in started.payload.intake.text  # stored as UTF-8, not escaped
    assert started.payload.intake.sha256 == hashlib.sha256(
        started.payload.intake.text.encode("utf-8")).hexdigest()


def test_run_ids_are_unique_and_safe(tmp_path) -> None:
    from adra.run import new_run_id, start_run_sync

    ids = {new_run_id() for _ in range(200)}
    assert len(ids) == 200
    with pytest.raises(ValueError):
        start_run_sync("improve", {}, settings=make_settings(tmp_path), run_id="../escape")
