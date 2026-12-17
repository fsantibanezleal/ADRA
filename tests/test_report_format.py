"""I-10: one report renderer for code_review and pr_eval."""

from __future__ import annotations

import json
import re

from _helpers import ScriptedModel, make_settings

from adra import rubric
from adra.events import FindingRecord
from adra.report import TABLE_HEADER, render_review
from adra.run import PullRequestSource, run_skill
from adra.state import Finding, Severity

HEADER = "| Severity | ID | Location | Finding | Impact | Evidence | Source |"
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2, "nit": 3}


def _rows(markdown: str) -> list[list[str]]:
    lines = markdown.splitlines()
    start = lines.index(HEADER) + 2
    rows = []
    for line in lines[start:]:
        if not line.startswith("| "):
            break
        rows.append([cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]])
    return rows


def _pr(number: int) -> PullRequestSource:
    return PullRequestSource(number=number, binding={"provider": "emulator"})


def test_findings_carry_an_impact_and_every_built_in_item_states_one():
    assert "impact" in Finding.__dataclass_fields__
    assert "impact" in FindingRecord.model_fields
    assert all(item.impact for item in rubric.RUBRIC)
    assert rubric.get("swallowed_error").to_finding().impact == rubric.get("swallowed_error").impact
    assert TABLE_HEADER == HEADER


def test_code_review_report_has_the_intent_paragraph_and_one_sorted_table(tmp_path):
    result = run_skill("code_review", settings=make_settings(tmp_path), source=_pr(101))
    review = result.artifacts["review.md"]
    assert "## Intended change" in review
    assert "payments: retry wrapper for settlement calls" in review
    rows = _rows(review)
    assert rows and [SEVERITY_ORDER[r[0]] for r in rows] == sorted(
        SEVERITY_ORDER[r[0]] for r in rows)
    ids = [r[1] for r in rows]
    assert {"language_leak", "test_discoverability", "zero_tests_no_data"} <= set(ids)
    leak = next(r for r in rows if r[1] == "language_leak")
    assert leak[2] == "payments/settlement/py_retry_test.py:1"
    assert leak[4]  # impact column
    assert leak[6].startswith("deterministic")
    # A tool finding built without an impact still shows its rubric item's impact.
    for row in rows:
        if row[1] in {item.id for item in rubric.RUBRIC}:
            assert row[4] == rubric.get(row[1]).impact, row


def test_deterministic_and_semantic_findings_share_the_table(tmp_path):
    semantic = {"severity": "major", "rubric_id": "swallowed_error",
                "message": "the broad except hides gateway failures",
                "location": "payments/settlement/py_retry_test.py:5"}
    unlocated = {"severity": "minor", "rubric_id": "minimum_functional",
                 "message": "the retry comment is filler"}
    model = ScriptedModel({"code_review": [json.dumps(
        {"summary": "Review.", "semantic_findings": [semantic, unlocated]})]})
    result = run_skill("code_review", settings=make_settings(tmp_path), source=_pr(101),
                       model=model)
    rows = _rows(result.artifacts["review.md"])
    sources = {r[1]: r[6] for r in rows}
    assert sources["swallowed_error"].startswith("semantic")
    assert sources["language_leak"].startswith("deterministic")
    assert next(r for r in rows if r[1] == "minimum_functional")[2] == "unlocated"


def test_pr_eval_uses_the_same_renderer(tmp_path):
    result = run_skill("pr_eval", settings=make_settings(tmp_path), source=_pr(102))
    verdict = result.artifacts["pr_verdict.md"]
    assert "## Intended change" in verdict and "catalog: split current-state table" in verdict
    ids = [r[1] for r in _rows(verdict)]
    assert {"destructive_deletions", "dropped_bundle_resource", "bundle_validate"} <= set(ids)
    assert "pr_body.md" in result.artifacts


def test_an_explicit_intent_wins_over_the_title(tmp_path):
    intake = {"diff": "+++ b/src/app.py\n@@ -0,0 +1,1 @@\n+x = 1\n", "objective": "title",
              "intended_change": {"intent": "Add the settlement counter."}}
    review = run_skill("code_review", intake, settings=make_settings(tmp_path)).artifacts[
        "review.md"]
    assert "Add the settlement counter." in review and "title" not in review.split(
        "## Intended change", 1)[1].split("##", 1)[0]


def test_the_report_is_deterministic(tmp_path):
    first = run_skill("code_review", settings=make_settings(tmp_path / "a"), source=_pr(101))
    second = run_skill("code_review", settings=make_settings(tmp_path / "b"), source=_pr(101))
    assert first.artifacts["review.md"] == second.artifacts["review.md"]


def test_cells_are_escaped_and_rows_sorted_by_severity_then_id():
    findings = [
        Finding(Severity.MINOR, "x", "b | pipe", location="a.py:1", rubric_id="zeta"),
        Finding(Severity.BLOCKER, "x", "line1\nline2", location="b.py:2", rubric_id="beta"),
        Finding(Severity.BLOCKER, "x", "first", location="c.py:3", rubric_id="alpha"),
    ]
    text = render_review(title="Code review (escalate)", intended="Do one thing.",
                         findings=findings, deterministic_ids={"beta"}, filtered=[],
                         code_skill=True)
    rows = _rows(text)
    assert [r[1] for r in rows] == ["alpha", "beta", "zeta"]
    assert "b \\| pipe" in text and "line1 line2" in text
