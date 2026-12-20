"""Export the ``adra-run`` contract: its JSON Schema and one example per record line type.

    python scripts/export_run_schema.py           # write the files
    python scripts/export_run_schema.py --check   # exit 1 when a file is missing or stale

The owner of the contract is ``adra/events.py``; this script only renders it to
``docs/contracts/adra-run.schema.json`` and ``docs/contracts/examples/<type>.json``. The
output is deterministic (fixed ids, timestamps and placeholder values), so ``--check`` is
a byte comparison.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adra import events
from adra.catalog import data_default
from adra.events import TextBlob

CONTRACTS = REPO_ROOT / "docs" / "contracts"
SCHEMA_FILE = CONTRACTS / "adra-run.schema.json"
EXAMPLES = CONTRACTS / "examples"

_RUN_ID = "20261217-120000-0123456789"
_MODEL = data_default("mock")
_T0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)


def _ts(seq: int) -> datetime:
    return _T0 + timedelta(milliseconds=250 * seq)


def _blob(text: str, limit: int = 65536) -> dict:
    return TextBlob.of(text, limit).model_dump(mode="json")


def _finding(**kw: str) -> dict:
    base = {"severity": "major", "category": "ci", "rubric_id": "", "message": "",
            "location": "", "evidence": "", "suggested_fix": "", "source": "",
            "impact": ""}
    base.update(kw)
    return base


def _payloads() -> dict[str, tuple[int, dict]]:
    """``event type -> (seq, payload)`` of one coherent example run."""
    intake = json.dumps({"diff": "+++ b/src/app.py\n+x = 1\n"}, sort_keys=True)
    ci_output = "Ran 4 tests in 0.12s\n\nOK\n"
    exact_ci = _finding(
        severity="major", category="ci", rubric_id="exact_ci_repro",
        message="Exact CI command reproduced: A 'green' verdict requires reproducing the "
                "exact CI command, not an approximation; otherwise the build state is "
                "unverified.",
        evidence="no CI command declared for this review", source="critic",
        impact="The build state is unverified; a red CI can merge as green.")
    return {
        "run.started": (1, {
            "skill": "code_review", "provider": "mock", "model": _MODEL,
            "models": {"plan": f"mock:{_MODEL}", "generate": f"mock:{_MODEL}",
                       "critic": f"mock:{_MODEL}", "judge": f"mock:{_MODEL}",
                       "refute": f"mock:{_MODEL}"},
            "adra_version": "0.8.0", "contract_version": events.CONTRACT_VERSION,
            "settings": {"provider": "mock", "max_rounds": 3, "api_keys_present": []},
            "intake": _blob(intake),
            "source": {"provider": "emulator", "number": 101},
            "rules": {"contract": "adra-rules-pack 1.0.0",
                      "packs": [{"name": "example-review-pack", "version": "1.0.0",
                                 "description": "Example rules pack."}],
                      "built_in_rubric_items": 26,
                      "items": [{"kind": "rubric", "id": "swallowed_error",
                                 "origin": "example-review-pack",
                                 "file": "rubric/team-overrides.yaml", "severity": "blocker"},
                                {"kind": "filter", "id": "pytest_suffix_discovery",
                                 "origin": "example-review-pack", "file": "filters.yaml",
                                 "action": "downgrade"}]},
            "skill_origin": "built-in"}),
        "node.started": (2, {"node": "plan", "round": 0}),
        "node.finished": (3, {"node": "plan", "round": 0, "outcome": "ok",
                              "duration_ms": 0.4,
                              "detail": {"skill": "code_review",
                                         "model": f"mock:{_MODEL}"}}),
        "tool.result": (5, {
            "name": "ci_command", "tool": "ci_command", "ran": True, "reason": "",
            "command": ["python", "-m", "pytest", "-q"], "exit_code": 0,
            "duration_ms": 812.5, "timed_out": False, "output": _blob(ci_output),
            "findings": [], "data": {"command": "python -m pytest -q", "returncode": 0,
                                     "tests": 4, "coverage_pct": None, "no_data": False,
                                     "replayed": False}}),
        "model.call": (8, {
            "node": "code_review", "model": f"mock:{_MODEL}", "duration_ms": 0.2,
            "system": _blob("You are a senior code reviewer.\n\n[[ADRA-NODE:code_review]]"),
            "user": _blob("Review this diff. Return JSON {summary, semantic_findings}."),
            "response": _blob('{"summary": "offline review", "semantic_findings": []}'),
            "usage": {"input_tokens": 412, "output_tokens": 37, "total_tokens": 449,
                      "requests": 1},
            "error": None}),
        "critic.verdict": (11, {
            "round": 0, "clean": False, "grounding_only": True, "blocking": [exact_ci],
            "advisories": [_finding(
                severity="minor", category="ci", rubric_id="test_discoverability",
                message="Test discoverability: Test files must match the CI discovery "
                        "pattern.", location="src/app_test.py",
                evidence="src/app_test.py", source="test_discovery",
                impact="The test never runs; its checks give false confidence.")],
            "attacks_tried": ["exact_ci_repro", "unverified_claim"],
            "notes": "",
            "filtered": [{
                "finding": _finding(
                    severity="major", category="ci", rubric_id="test_discoverability",
                    message="Test discoverability: Test files must match the CI discovery "
                            "pattern.", location="src/app_test.py",
                    evidence="src/app_test.py", source="test_discovery",
                    impact="The test never runs; its checks give false confidence."),
                "action": "downgrade",
                "reason": "The repositories of this pack run pytest.",
                "origin": "example-review-pack:filters.yaml#pytest_suffix_discovery",
                "original_severity": "major", "new_severity": "minor"}]}),
        "revise": (13, {
            "round": 1, "mode": "model",
            "unresolved": ["Contract drift: the change widens a public signature."],
            "draft": _blob('{"summary": "revised review", "semantic_findings": []}')}),
        "run.decided": (18, {
            "status": "escalated",
            "reason": "every blocking finding comes from deterministic grounding "
                      "(exact_ci_repro); a revision of the draft cannot clear it, so the run "
                      "escalated after 1 critic pass(es)",
            "rounds": 0, "critic_passes": 1, "duration_ms": 41.7,
            "artifacts": {"review.md": _blob("# Code review (escalate)\n")}}),
        "run.failed": (9, {"error_type": "ConnectorUnavailable",
                           "message": "connector azure_devops is unavailable: no credential "
                                      "configured (source: none)",
                           "node": "intake", "duration_ms": 3.1}),
        "run.cancelled": (7, {"node": "ground", "phase": "running", "duration_ms": 1520.0}),
    }


def examples() -> dict[str, dict]:
    """File name -> example document (every event type, plus a note and a seal line)."""
    out: dict[str, dict] = {}
    for event_type, (seq, payload) in _payloads().items():
        event = events.make_event(event_type, run_id=_RUN_ID, seq=seq, payload=payload,
                                  ts=_ts(seq))
        out[f"{event_type}.json"] = event.model_dump(mode="json")
    note = events.RecordNote(type="record.note", ts=_ts(19), kind="sink_error",
                             sink="console_sink", message="ValueError: sink exploded",
                             after_seq=1)
    seal = events.RecordSeal(type="record.seal", ts=_ts(20), events=18, sha256="0" * 64)
    out["record.note.json"] = note.model_dump(mode="json")
    out["record.seal.json"] = seal.model_dump(mode="json")
    return out


def _render(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def rendered() -> dict[Path, str]:
    files = {SCHEMA_FILE: _render(events.run_schema())}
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
            print(f"unexpected example: docs/contracts/examples/{name}")
        if stale or extra:
            print("run: python scripts/export_run_schema.py")
            return 1
        print(f"adra-run {events.CONTRACT_VERSION}: schema and {len(expected_examples)} "
              "examples are current")
        return 0
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()} and "
          f"{len(expected_examples)} examples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
