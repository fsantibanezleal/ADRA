"""The judge: rubric-based scoring with documented bias mitigations, as a comparison API.

The judge is NOT a stage of the run loop: accept or escalate stays with the blocking
critic (ADR-0005). The judge compares finished work: two stored runs
(:func:`compare_runs`, also :meth:`adra.run.RunStore.compare` and
``python -m adra runs compare A B``) or several candidate drafts (:func:`rank_drafts`).

When ADRA scores an artifact it is acting as an LLM-as-a-judge, which has
well-documented failure modes (position, verbosity, self-preference bias). This module
bakes in the standard mitigations:

- **Swap-and-average** for any pairwise comparison (evaluate twice, both orders).
- **Reference-anchored** scoring (anchor to the exact CI command / the existing
  repo convention / the data contract) rather than prompt-only.
- **Rubric-based** deterministic criteria with explicit weights.

See ``refs/`` (LLM-as-judge bias mitigations) for sources.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from adra.llm import ChatModel, MockChatModel, invoke_text
from adra.nodes import Node
from adra.utils import load_prompt, parse_json

if TYPE_CHECKING:
    from adra.config import Settings
    from adra.run import RunStore

# Default rubric: criterion -> weight. Tuned to our priorities (correctness and
# evidence dominate; style is a tie-breaker).
DEFAULT_RUBRIC: dict[str, float] = {
    "correctness": 0.30,
    "evidence_grounding": 0.25,  # claims backed by a second method / exact command
    "conformance": 0.20,  # matches existing repo convention / contract
    "minimum_functional": 0.15,  # only what advances the result
    "clarity": 0.10,
}


@dataclass
class Score:
    total: float
    by_criterion: dict[str, float] = field(default_factory=dict)
    reference_used: str = ""
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "total": round(self.total, 3),
            "by_criterion": {k: round(v, 3) for k, v in self.by_criterion.items()},
            "reference_used": self.reference_used,
            "notes": self.notes,
        }


def score(
    model: ChatModel,
    artifact: str,
    reference: str = "",
    rubric: dict[str, float] | None = None,
) -> Score:
    """Score a single artifact against a reference using the weighted rubric."""
    rubric = rubric or DEFAULT_RUBRIC
    criteria = ", ".join(rubric)
    user = (
        "Score the ARTIFACT against the REFERENCE on each criterion in [0,1]. "
        "Anchor to the reference; do not reward verbosity. Return JSON "
        f"{{scores: {{<criterion>: float}}, notes: str}}. Criteria: {criteria}.\n\n"
        f"REFERENCE:\n{reference or '(none)'}\n\nARTIFACT:\n{artifact}"
    )
    system = load_prompt("judge") or "You are a rubric-based judge."
    data = parse_json(invoke_text(model, system, user, node=Node.JUDGE))
    raw = data.get("scores", {}) if isinstance(data, dict) else {}
    by = {c: float(raw.get(c, 0.7)) for c in rubric}  # mock-safe default
    total = sum(by[c] * w for c, w in rubric.items())
    return Score(total=total, by_criterion=by, reference_used=reference[:80],
                 notes=str(data.get("notes", "")))


def _pairwise(
    model: ChatModel,
    first: str,
    second: str,
    reference: str = "",
    rubric: dict[str, float] | None = None,
) -> tuple[float, float, str]:
    """Score two artifacts presented TOGETHER, in this exact order (FIRST, SECOND).

    Both candidates sit in one prompt so the model judges them head-to-head; the
    caller varies the order across calls to expose position bias. Returns
    ``(first_total, second_total, notes)`` as weighted-rubric totals.
    """
    rubric = rubric or DEFAULT_RUBRIC
    criteria = ", ".join(rubric)
    user = (
        "Two candidate artifacts (FIRST and SECOND) answer the same task. Score EACH "
        "against the REFERENCE on every criterion in [0,1]; anchor to the reference and "
        "do not reward verbosity or length. Return JSON "
        f"{{first: {{<criterion>: float}}, second: {{<criterion>: float}}, notes: str}}. "
        f"Criteria: {criteria}.\n\nREFERENCE:\n{reference or '(none)'}\n\n"
        f"FIRST:\n{first}\n\nSECOND:\n{second}"
    )
    system = load_prompt("judge") or "You are a rubric-based judge."
    data = parse_json(invoke_text(model, system, user, node=Node.JUDGE))
    data = data if isinstance(data, dict) else {}

    def _total(key: str) -> float:
        raw = data.get(key, {})
        raw = raw if isinstance(raw, dict) else {}
        return sum(float(raw.get(c, 0.7)) * w for c, w in rubric.items())  # mock-safe default

    return _total("first"), _total("second"), str(data.get("notes", ""))


def compare(
    model: ChatModel,
    a: str,
    b: str,
    reference: str = "",
    rubric: dict[str, float] | None = None,
    swap_average: bool = True,
) -> dict:
    """Pairwise winner with a real position-bias mitigation (swap-and-average).

    A and B are scored head-to-head in one prompt (A first); when ``swap_average`` they
    are scored again with the order reversed (B first). Each artifact's two scores are
    averaged, and a winner is ``position_consistent`` only when it wins in BOTH orders;
    otherwise the averaged total breaks the tie. Because A occupies the first slot in the
    forward call and the second slot in the reverse call (and vice-versa for B), the swap
    genuinely varies artifact position, so it exercises and mitigates position bias rather
    than re-running an identical call.
    """
    fa, fb, fnotes = _pairwise(model, a, b, reference, rubric)  # A first, B second
    forward = "A" if fa >= fb else "B"
    result = {
        "forward": {"A": round(fa, 3), "B": round(fb, 3), "winner": forward},
        "winner": forward,
        "position_consistent": True,
        "notes": fnotes,
    }
    if swap_average:
        rb, ra, _ = _pairwise(model, b, a, reference, rubric)  # B first, A second
        reverse = "A" if ra >= rb else "B"
        avg_a = (fa + ra) / 2  # A's first-slot + second-slot scores
        avg_b = (fb + rb) / 2  # B's second-slot + first-slot scores
        winner = "A" if avg_a >= avg_b else "B"
        result.update(
            reverse={"A": round(ra, 3), "B": round(rb, 3), "winner": reverse},
            averaged={"A": round(avg_a, 3), "B": round(avg_b, 3), "winner": winner},
            position_consistent=(forward == reverse),
            winner=winner,
        )
    return result


@dataclass(frozen=True)
class RunComparison:
    """The judge's comparison of two stored runs. ``winner`` is the run id of the better
    artifacts, ``None`` when the averaged scores tie (``inconclusive``)."""

    run_a: str
    run_b: str
    winner: str | None
    inconclusive: bool
    position_consistent: bool
    scores: dict[str, float]
    model: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RankedDraft:
    """One candidate draft's place in :func:`rank_drafts`."""

    index: int
    total: float
    by_criterion: dict[str, float]


def _artifacts_of(store: RunStore, run_id: str) -> str:
    stored = store.open(run_id)  # KeyError when the run has no record
    artifacts: dict[str, str] = {}
    for event in reversed(stored.snapshot()):
        if event.type == "run.decided":
            artifacts = {name: blob.text for name, blob in event.payload.artifacts.items()}
            break
    if not artifacts:
        raise ValueError(f"run {run_id!r} has no artifact to compare "
                         f"(status {stored.status})")
    return "\n\n".join(f"## {name}\n{text}" for name, text in sorted(artifacts.items()))


def _judge_model(settings: Settings | None) -> ChatModel:
    if settings is None or settings.offline:
        return MockChatModel()
    from adra.llm import ModelRouter

    return ModelRouter(settings).for_role("judge")


def compare_runs(store: RunStore | Path | str, run_a: str, run_b: str, *,
                 model: ChatModel | None = None, settings: Settings | None = None,
                 reference: str = "", rubric: dict[str, float] | None = None) -> RunComparison:
    """Compare the artifacts of two stored runs with swap-and-average (see :func:`compare`).

    Args:
        store: A :class:`adra.run.RunStore` or the directory of the run records.
        run_a, run_b: The run ids.
        model: The judge model; default the ``judge`` role of ``settings`` (the offline
            mock without settings).
        settings: Settings for the judge role and ``judge_swap_average``.
        reference: The reference to anchor the scores to.

    Raises:
        KeyError: a run id without a record. ValueError: a run without artifacts (failed or
        cancelled).
    """
    from adra.run import RunStore

    runs = store if isinstance(store, RunStore) else RunStore(store)
    text_a, text_b = _artifacts_of(runs, run_a), _artifacts_of(runs, run_b)
    judge = model or _judge_model(settings)
    swap = bool(getattr(settings, "judge_swap_average", True)) if settings is not None else True
    result = compare(judge, text_a, text_b, reference, rubric, swap_average=swap)
    totals = result.get("averaged") or result["forward"]
    score_a, score_b = float(totals["A"]), float(totals["B"])
    inconclusive = abs(score_a - score_b) < 1e-9
    winner = None if inconclusive else (run_a if score_a > score_b else run_b)
    return RunComparison(run_a=run_a, run_b=run_b, winner=winner, inconclusive=inconclusive,
                         position_consistent=bool(result["position_consistent"]),
                         scores={run_a: score_a, run_b: score_b},
                         model=getattr(judge, "model_id", "") or type(judge).__name__,
                         detail=result)


def rank_drafts(model: ChatModel, drafts: list[str], reference: str = "",
                rubric: dict[str, float] | None = None) -> list[RankedDraft]:
    """Rank candidate drafts by their rubric score against ``reference`` (best first; a
    tie keeps the input order)."""
    scored = [(i, score(model, draft, reference, rubric)) for i, draft in enumerate(drafts)]
    ranked = sorted(scored, key=lambda pair: (-pair[1].total, pair[0]))
    return [RankedDraft(index=i, total=round(s.total, 6), by_criterion=dict(s.by_criterion))
            for i, s in ranked]
