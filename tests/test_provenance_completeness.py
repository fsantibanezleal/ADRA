"""I-25: provenance completeness. Timezone-aware ISO date-times, per-node durations, full
prompts and responses (or their SHA-256 past the size limit, a setting), token usage
when the provider returns it, tool commands, and a content hash of the whole record."""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta

from _helpers import make_settings, read_record

from adra.config import Limits
from adra.events import Usage
from adra.llm import MockChatModel


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _aware_utc(text: str) -> bool:
    return datetime.fromisoformat(text).utcoffset() == timedelta(0)


def test_record_is_complete_and_hashed(tmp_path) -> None:
    from adra.run import PullRequestSource, run_skill

    result = run_skill("code_review", settings=make_settings(tmp_path),
                       source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    events, _, seal, raw = read_record(result.record_path)
    assert all(_aware_utc(e["ts"]) for e in events)
    finished = [e for e in events if e["type"] == "node.finished"]
    assert finished and all(e["payload"]["duration_ms"] >= 0 for e in finished)
    calls = [e for e in events if e["type"] == "model.call"]
    assert calls
    for call in calls:
        for part in ("system", "user", "response"):
            blob = call["payload"][part]
            assert not blob["truncated"] and blob["sha256"] == _sha(blob["text"])
            assert blob["length"] == len(blob["text"])
        assert "[[ADRA-NODE:" in call["payload"]["system"]["text"]  # the full prompt
        assert call["payload"]["duration_ms"] >= 0 and call["payload"]["model"]
    tools = [e for e in events if e["type"] == "tool.result"]
    assert {t["payload"]["name"] for t in tools} >= {"lang_scan", "test_discovery",
                                                       "ci_command"}
    body = raw[: raw.rstrip(b"\n").rfind(b"\n") + 1]
    assert seal["sha256"] == hashlib.sha256(body).hexdigest()
    summary = json.loads((tmp_path / "runs" / f"{result.run_id}.json").read_text("utf-8"))
    assert summary["record_sha256"] == seal["sha256"]
    assert _aware_utc(summary["started_at"]) and _aware_utc(summary["ended_at"])
    assert summary["duration_ms"] >= 0 and summary["status"] == "escalated"
    assert all(_aware_utc(step["t"]) and "duration_ms" in step for step in summary["steps"])


def test_text_past_the_limit_is_kept_as_hash_and_prefix(tmp_path) -> None:
    from adra.run import run_skill

    limit = 200
    result = run_skill("improve", {"context": "x" * 5000},
                       settings=make_settings(tmp_path, limits=Limits(max_text_chars=limit)))
    events, _, _, _ = read_record(result.record_path)
    started = events[0]["payload"]["intake"]
    assert started["truncated"] and started["length"] > limit
    assert len(started["text"]) == limit
    calls = [e for e in events if e["type"] == "model.call"]
    user = calls[0]["payload"]["user"]
    assert user["truncated"] and len(user["text"]) == limit and user["length"] > limit
    assert len(user["sha256"]) == 64


def test_tool_result_carries_command_exit_code_duration_and_output_hash(tmp_path) -> None:
    from adra.run import run_skill

    code = "print('ok ' * 2000); print('Ran 3 tests in 0.1s'); print('OK')"
    repo = tmp_path / "repo"
    repo.mkdir()
    result = run_skill(
        "code_review", {"diff": "+++ b/src/a.py\n+x = 1\n", "ci_command": [sys.executable, "-c",
                                                                           code]},
        settings=make_settings(tmp_path, allow_external_calls=True, repo_path=repo,
                               limits=Limits(tool_output_chars=100)))
    events, _, _, _ = read_record(result.record_path)
    ci = next(e for e in events if e["type"] == "tool.result"
              and e["payload"]["name"] == "ci_command")["payload"]
    assert ci["command"] == [sys.executable, "-c", code]
    assert ci["exit_code"] == 0 and ci["duration_ms"] > 0 and not ci["timed_out"]
    out = ci["output"]
    assert out["truncated"] and len(out["text"]) == 100 and out["length"] > 4000
    full = result.state.grounding["ci_command"].output
    assert out["sha256"] == _sha(full) and out["length"] == len(full)
    assert result.status == "accepted"


class _UsageModel(MockChatModel):
    model_id = "test:usage"

    def generate_with_usage(self, system, user):
        return self.generate(system, user), Usage(input_tokens=11, output_tokens=7,
                                                  total_tokens=18, requests=1)


def test_token_usage_is_recorded_when_the_provider_returns_it(tmp_path) -> None:
    from adra.run import run_skill

    result = run_skill("improve", {"context": "x"}, settings=make_settings(tmp_path),
                       model=_UsageModel())
    events, _, _, _ = read_record(result.record_path)
    calls = [e for e in events if e["type"] == "model.call"]
    assert calls and all(c["payload"]["usage"]["input_tokens"] == 11 for c in calls)
    summary = json.loads((tmp_path / "runs" / f"{result.run_id}.json").read_text("utf-8"))
    assert summary["usage"]["input_tokens"] == 11 * len(calls)
    assert summary["usage"]["output_tokens"] == 7 * len(calls)


def test_offline_mock_reports_no_usage(tmp_path) -> None:
    from adra.run import run_skill

    result = run_skill("improve", {"context": "x"}, settings=make_settings(tmp_path))
    events, _, _, _ = read_record(result.record_path)
    assert all(e["payload"]["usage"] is None for e in events if e["type"] == "model.call")
