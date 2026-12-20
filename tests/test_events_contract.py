"""I-02 and the ``adra-run`` 1.0.0 contract: typed events, the JSON Schema file, the
examples, and the producer test (a run on the offline emulator emits events that
validate against the schema file, in order, with sequence numbers 1..n and exactly one
terminal event)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from datetime import datetime, timedelta, timezone

import pytest
from _helpers import EXAMPLES_DIR, REPO_ROOT, load_schema, make_settings, read_record
from pydantic import ValidationError

jsonschema = pytest.importorskip("jsonschema")

EXPORTER = REPO_ROOT / "scripts" / "export_run_schema.py"


def _exporter():
    spec = importlib.util.spec_from_file_location("export_run_schema", EXPORTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _started(**over):
    from adra import events

    payload = {
        "skill": "improve", "provider": "mock", "model": "m", "models": {"generate": "mock:m"},
        "adra_version": "0.7.0", "contract_version": events.CONTRACT_VERSION,
        "settings": {}, "intake": events.TextBlob.of("{}", 100), "source": None,
    }
    return events.make_event("run.started", run_id="r-1", seq=1,
                             payload=payload, **over)


def test_contract_identity() -> None:
    from adra import events

    assert events.CONTRACT_NAME == "adra-run"
    assert events.CONTRACT_VERSION == "1.2.0"  # 1.2.0 (2026-12-17, issue 40): additive
    assert set(events.RUN_STATUSES) == {
        "queued", "running", "accepted", "escalated", "failed", "cancelled"}
    assert set(events.TERMINAL_EVENT_TYPES) == {"run.decided", "run.failed", "run.cancelled"}
    for required in ("run.started", "node.started", "node.finished", "tool.result",
                     "critic.verdict", "revise", "run.decided", "run.failed", "run.cancelled"):
        assert required in events.EVENT_TYPES


def test_contract_1_1_0_is_additive_over_1_0_0() -> None:
    """A 1.0.0 producer's events (without the new fields) still validate; the new fields
    (finding impact, filtered findings, rules provenance, skill origin) are optional."""
    from adra import events

    finding = {"severity": "major", "category": "ci", "message": "m"}
    old_verdict = {"round": 0, "clean": False, "grounding_only": True, "blocking": [finding]}
    events.make_event("critic.verdict", run_id="r-1", seq=2, payload=old_verdict)
    new_verdict = {**old_verdict, "blocking": [{**finding, "impact": "builds stay red"}],
                   "filtered": [{"finding": finding, "action": "downgrade", "reason": "r",
                                 "origin": "pack:filters.yaml#x", "original_severity": "major",
                                 "new_severity": "minor"}]}
    ev = events.make_event("critic.verdict", run_id="r-1", seq=2, payload=new_verdict)
    assert ev.payload.filtered[0].finding.message == "m"
    assert _started().payload.rules is None and _started().payload.skill_origin is None
    for name in ("filtered",):
        assert name in events.CriticVerdictPayload.model_fields
    for name in ("rules", "skill_origin"):
        assert name in events.RunStartedPayload.model_fields


def test_events_are_frozen_and_forbid_extra_fields() -> None:
    from adra import events

    ev = _started()
    with pytest.raises(ValidationError):
        ev.seq = 2  # type: ignore[misc]
    data = ev.model_dump(mode="json")
    data["unexpected"] = 1
    with pytest.raises(ValidationError):
        events.parse_event(data)
    bad_payload = ev.model_dump(mode="json")
    bad_payload["payload"]["unexpected"] = 1
    with pytest.raises(ValidationError):
        events.parse_event(bad_payload)


def test_timestamps_are_timezone_aware_utc() -> None:
    from adra import events

    ev = _started()
    assert ev.ts.tzinfo is not None and ev.ts.utcoffset() == timedelta(0)
    text = ev.model_dump(mode="json")["ts"]
    assert datetime.fromisoformat(text).utcoffset() == timedelta(0)
    data = ev.model_dump(mode="json")
    data["ts"] = "2026-12-17T10:00:00"  # naive
    with pytest.raises(ValidationError):
        events.parse_event(data)
    data["ts"] = datetime(2026, 12, 17, 10, tzinfo=timezone(timedelta(hours=-3))).isoformat()
    with pytest.raises(ValidationError):
        events.parse_event(data)


def test_sequence_numbers_start_at_one() -> None:
    from adra import events

    data = _started().model_dump(mode="json")
    data["seq"] = 0
    with pytest.raises(ValidationError):
        events.parse_event(data)


def test_schema_file_is_current() -> None:
    exporter = _exporter()
    assert exporter.main(["--check"]) == 0
    from adra import events

    assert load_schema() == json.loads(json.dumps(events.run_schema()))


def test_examples_cover_every_event_type_and_validate() -> None:
    from adra import events

    schema = load_schema()
    validator = jsonschema.Draft202012Validator(schema)
    for event_type in events.EVENT_TYPES:
        path = EXAMPLES_DIR / f"{event_type}.json"
        assert path.exists(), f"missing example for {event_type}"
        data = json.loads(path.read_text(encoding="utf-8"))
        validator.validate(data)
        assert events.parse_event(data).type == event_type


def _validate_stream(collected: list, schema: dict) -> None:
    from adra import events

    validator = jsonschema.Draft202012Validator(schema)
    assert [ev.seq for ev in collected] == list(range(1, len(collected) + 1))
    terminal = [ev for ev in collected if ev.type in events.TERMINAL_EVENT_TYPES]
    assert len(terminal) == 1 and terminal[0] is collected[-1]
    assert collected[0].type == "run.started"
    for ev in collected:
        validator.validate(ev.model_dump(mode="json"))


@pytest.mark.parametrize(("skill", "number"), [("code_review", 101), ("pr_eval", 102),
                                               ("code_review", 104)])
def test_producer_emulator_run_validates_against_schema_file(tmp_path, skill, number) -> None:
    from adra.run import PullRequestSource, run_skill

    collected: list = []
    result = run_skill(skill, settings=make_settings(tmp_path),
                       source=PullRequestSource(number=number,
                                                binding={"provider": "emulator"}),
                       on_event=collected.append)
    assert result.status in ("accepted", "escalated")
    schema = load_schema()
    _validate_stream(collected, schema)
    # The record holds exactly the same events, in the same order.
    recorded, _, seal, _ = read_record(result.record_path)
    assert recorded == [ev.model_dump(mode="json") for ev in collected]
    assert seal is not None and seal["events"] == len(collected)


def test_async_iterator_yields_the_same_stream(tmp_path) -> None:
    from adra.run import PullRequestSource, start_run

    async def main():
        handle = await start_run("code_review", settings=make_settings(tmp_path),
                                 source=PullRequestSource(number=103,
                                                          binding={"provider": "emulator"}))
        streamed = [ev async for ev in handle.events()]
        result = await handle.wait()
        again = [ev async for ev in handle.events()]  # replay after the end
        return streamed, again, result

    streamed, again, result = asyncio.run(main())
    _validate_stream(streamed, load_schema())
    assert again == streamed
    assert streamed[-1].type == "run.decided"
    assert streamed[-1].payload.status == result.status
