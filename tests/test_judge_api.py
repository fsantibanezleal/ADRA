"""I-27: the judge is a comparison API over stored runs, never a loop stage."""

from __future__ import annotations

import json
import re

import pytest
from _helpers import REPO_ROOT, events_of, make_settings

from adra.__main__ import main
from adra.events import NodeStartedPayload
from adra.judge import RunComparison, compare_runs, rank_drafts
from adra.llm import ChatModel
from adra.run import PullRequestSource, RunStore, run_skill

_FIRST = re.compile(r"FIRST:\n(.*?)\n\nSECOND:\n(.*)", re.DOTALL)


class MarkerJudge(ChatModel):
    """Scores an artifact high when it carries ``marker``, low otherwise."""

    model_id = "test:marker-judge"

    def __init__(self, marker: str) -> None:
        self.marker = marker

    def _score(self, text: str) -> dict:
        value = 0.9 if self.marker in text else 0.4
        return {c: value for c in ("correctness", "evidence_grounding", "conformance",
                                   "minimum_functional", "clarity")}

    def generate(self, system: str, user: str) -> str:
        if match := _FIRST.search(user):
            return json.dumps({"first": self._score(match.group(1)),
                               "second": self._score(match.group(2)), "notes": ""})
        return json.dumps({"scores": self._score(user.split("ARTIFACT:", 1)[-1]), "notes": ""})


def _two_runs(root):
    settings = make_settings(root.parent, runs_dir=root)
    a = run_skill("code_review", settings=settings,
                  source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    b = run_skill("code_review", settings=settings,
                  source=PullRequestSource(number=103, binding={"provider": "emulator"}))
    return a, b


def test_compare_runs_reads_two_stored_runs_and_names_a_consistent_winner(tmp_path):
    root = tmp_path / "runs"
    a, b = _two_runs(root)
    result = compare_runs(root, a.run_id, b.run_id, model=MarkerJudge("consent/api"))
    assert isinstance(result, RunComparison)
    assert (result.run_a, result.run_b) == (a.run_id, b.run_id)
    assert result.winner == b.run_id and result.position_consistent
    assert not result.inconclusive and result.model == "test:marker-judge"
    assert result.scores[b.run_id] > result.scores[a.run_id]


def test_equal_scores_are_inconclusive_offline(tmp_path):
    root = tmp_path / "runs"
    a, b = _two_runs(root)
    result = RunStore(root).compare(a.run_id, b.run_id)
    assert result.inconclusive and result.winner is None and result.model.startswith("mock")


def test_unknown_or_artifact_less_runs_are_refused(tmp_path):
    root = tmp_path / "runs"
    a, _ = _two_runs(root)
    with pytest.raises(KeyError):
        compare_runs(root, a.run_id, "no-such-run")
    store = RunStore(root)
    handle = store.start("code_review", {"diff": "x"}, settings=make_settings(tmp_path),
                         run_id="queued-cancel")
    handle.cancel()
    handle.result(timeout=30)
    with pytest.raises(ValueError, match="no artifact"):
        compare_runs(root, a.run_id, "queued-cancel")


def test_rank_drafts_orders_candidates_by_rubric_score():
    ranked = rank_drafts(MarkerJudge("evidence:"), ["plain draft", "draft with evidence: rows",
                                                    "another plain draft"])
    assert [r.index for r in ranked] == [1, 0, 2]
    assert ranked[0].total > ranked[1].total


def test_the_loop_never_calls_the_judge(tmp_path):
    result = run_skill("code_review", settings=make_settings(tmp_path),
                       source=PullRequestSource(number=101, binding={"provider": "emulator"}))
    nodes = {ev.payload.node for ev in events_of(result, "model.call")}
    assert "judge" not in nodes
    assert "judge" not in NodeStartedPayload.model_fields["node"].annotation.__args__


def test_the_cli_compares_two_runs(tmp_path, capsys, monkeypatch):
    root = tmp_path / "runs"
    a, b = _two_runs(root)
    # The CLI builds its settings from the environment; the test pins the offline ones.
    monkeypatch.setattr("adra.__main__.load_settings", lambda **_: make_settings(tmp_path))
    assert main(["runs", "compare", a.run_id, b.run_id, "--runs-dir", str(root)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["run_a"] == a.run_id and printed["inconclusive"] is True


def test_no_doc_presents_the_judge_as_a_loop_stage():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Governed by **LLM-as-Judge + a blocking adversarial critic**" not in readme
    figures = (REPO_ROOT / "docs" / "_diagrams" / "figures.py").read_text(encoding="utf-8")
    assert '("scale", "judge", T.AMBER)' not in figures
    assert '"judge (API)"' in figures
    module_map = (REPO_ROOT / "docs" / "images" / "module_map.svg").read_text(encoding="utf-8")
    assert "judge (API)" in module_map
    adr = (REPO_ROOT / "docs" / "adr" / "ADR-0005-blocking-critic-and-escalation.md")
    assert "compare_runs" in adr.read_text(encoding="utf-8")
    for page in ("methodologies/02_llm-as-judge.md", "architecture/02_layered-design.md"):
        assert "outside the loop" in (REPO_ROOT / "docs" / page).read_text(encoding="utf-8")
