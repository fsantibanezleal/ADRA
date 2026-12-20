"""Scope-gated conformal rule selection (ADR-0013).

The selected set of a query is the mandatory set M of the scope decision table plus every
candidate of the scope-gated pool (the units whose scope does not fail) whose base score is
at least a threshold lambda-hat:

    C(x) = M(x) + { u in pool(x) : s(x, u) >= lambda-hat }

The threshold comes from conformal risk control (Angelopoulos, Bates, Fisch, Lei and
Schuster, "Conformal Risk Control", arXiv 2208.02814). The loss of a task is the missed
fraction of its applicable units (their Eq. 18, the false negative rate), bounded by B = 1
and non-increasing as the set grows. With n calibration tasks and their losses
L_i(lambda), the rule of their Eq. (4) picks the smallest set whose corrected risk meets
the target alpha:

    (n / (n + 1)) * R_n(lambda) + B / (n + 1) <= alpha,   R_n = mean of the L_i

The paper's parameter grows the set; here the set grows as the score threshold falls, so
lambda-hat is the **largest** calibration score whose corrected risk is at most alpha
(:func:`crc_threshold`). Under exchangeability of calibration and test tasks the expected
test loss is at most alpha (their Theorem 1); the held-out recall is then at least
1 - alpha in expectation, on the corpus the calibration came from.

Conventions, each recorded on the selection:

- **Empty applicable set.** A task with no applicable unit has loss 0 and counts in n.
- **Ties.** Every candidate whose score equals lambda-hat is in the set; the set is
  ordered by score (descending), then by rule id.
- **Small calibration.** When B / (n + 1) > alpha no threshold can meet alpha; the method
  returns the full candidate pool (``full_set_small_calibration``) or, on request, raises
  :class:`CalibrationTooSmall` naming the minimum n. Never a silent threshold.
- **No feasible score threshold.** When no calibration score meets alpha (some applicable
  units lie outside the pool or are unranked), lambda-hat is the paper's lambda_max: the
  full pool (``full_set_infeasible``).
- **Weights.** ``recency`` weights each calibration task by ``2 ** (-age / half_life)``
  and ``window`` keeps the tasks of the last ``window_days``; the corrected risk becomes
  ``(sum w_i L_i + w_test B) / (sum w_i + w_test)`` with ``w_test = 1``, the form of the
  weighted rule for covariate shift (their Section 4.1, Eq. 26). Recency weights are a
  heuristic for drift, not the likelihood ratio that rule assumes: the guarantee is not
  claimed for them.
- **Calibration never sees a test task.** :meth:`Calibration.check_disjoint` refuses a
  calibration that shares a task or an incident group with the test side; the harness
  calls it before any threshold is computed.

Uniform and window weights are computed in exact rational arithmetic; recency weights in
floating point with a tolerance of 1e-12 on the comparison with alpha.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from adra.context.corpus import Corpus, as_rules
from adra.context.models import (
    ConformalParams,
    ConformalRecord,
    ContextQuery,
    ContextSelection,
    ContextTask,
    MandatoryUnit,
    MethodRecord,
    MethodSpec,
    RankedCandidate,
    RuleUnit,
    SelectedUnit,
)
from adra.context.scope import decide
from adra.context.settings import ContextSettings
from adra.context.tokens import estimator_record, render_unit

if TYPE_CHECKING:
    from adra.context.selection import Ranking

LOSS_BOUND = 1.0
TOLERANCE = 1e-12
DEFAULT_SOURCE = ("the training side of the grouped temporal split at the manifest's "
                  "split cutoff")


class CalibrationTooSmall(ValueError):
    """The calibration set is too small for the requested alpha."""


@dataclass(frozen=True)
class CalibrationTask:
    """One calibration task reduced to what the loss needs.

    ``scores`` holds the base score of each applicable unit in the candidate pool outside
    M (``None``: in the pool but not ranked by the base, so only the full pool holds it);
    ``mandatory_hits`` the applicable units in M; ``n_applicable`` every applicable unit,
    including those the scope layer removed (no threshold reaches them).
    """

    task_id: str
    timestamp: datetime
    incident_group: str | None
    scores: tuple[float | None, ...]
    n_applicable: int
    mandatory_hits: int

    def __post_init__(self) -> None:
        if self.mandatory_hits + len(self.scores) > self.n_applicable:
            raise ValueError(f"task {self.task_id}: more scored and mandatory units than "
                             "applicable units")


def _covered(task: CalibrationTask, threshold: float | None) -> int:
    if threshold is None:
        return task.mandatory_hits + len(task.scores)
    return task.mandatory_hits + sum(1 for s in task.scores
                                     if s is not None and s >= threshold)


def task_loss(task: CalibrationTask, threshold: float | None) -> float:
    """The missed fraction of the applicable units of ``task`` with the set at
    ``threshold`` (``None``: the full pool; ``math.inf``: M alone)."""
    if task.n_applicable == 0:
        return 0.0
    return (task.n_applicable - _covered(task, threshold)) / task.n_applicable


@dataclass(frozen=True)
class Calibration:
    """Calibration tasks of one base scorer and where they came from."""

    tasks: tuple[CalibrationTask, ...]
    base: str
    score: str
    source: str

    def check_disjoint(self, test_ids: Sequence[str], test_groups: Sequence[str | None]) -> None:
        """Raise when a test task or a test incident group is in the calibration."""
        ids = {t.task_id for t in self.tasks}
        shared = sorted(ids & set(test_ids))
        if shared:
            raise ValueError(f"the calibration holds test task(s) {', '.join(shared[:5])}: "
                             "lambda-hat must be computed on calibration tasks only")
        groups = {t.incident_group for t in self.tasks if t.incident_group}
        straddling = sorted(groups & {g for g in test_groups if g})
        if straddling:
            raise ValueError(f"incident group(s) {', '.join(straddling[:5])} straddle the "
                             "calibration and the test side")


@dataclass(frozen=True)
class Threshold:
    """The outcome of :func:`crc_threshold`.

    ``lambda_hat`` is a score threshold; ``math.inf`` means M alone (``mandatory_only``)
    and ``None`` the full pool (``full_set_*``).
    """

    lambda_hat: float | None
    kind: str
    corrected_risk: float | None
    empirical_risk: float | None
    n: int
    n_effective: float
    minimum_n: int
    weighting: str

    @property
    def record_value(self) -> float | None:
        """lambda-hat as written on a record (``None`` for M alone and the full pool)."""
        if self.lambda_hat is None or math.isinf(self.lambda_hat):
            return None
        return self.lambda_hat


def minimum_n(alpha: float, bound: float = LOSS_BOUND) -> int:
    """The smallest n with B / (n + 1) <= alpha (uniform weights)."""
    return max(1, math.ceil(Fraction(bound) / Fraction(alpha) - 1))


def _descending_scores(tasks: Sequence[CalibrationTask]) -> list[float]:
    return sorted({s for t in tasks for s in t.scores if s is not None}, reverse=True)


def _sweep(tasks: Sequence[CalibrationTask], weights: Sequence[Any], zero: Any,
           one: Callable[[int, int], Any]) -> list[tuple[float | None, Any]]:
    """Weighted loss sums at +inf, at each distinct score (descending) and at the full
    pool: ``[(threshold, sum_i w_i L_i(threshold)), ...]``."""
    total = zero
    events: dict[float, Any] = {}
    unranked = zero
    for task, w in zip(tasks, weights, strict=True):
        if task.n_applicable == 0 or not w:
            continue
        total += w * one(task.n_applicable - task.mandatory_hits, task.n_applicable)
        step = w * one(1, task.n_applicable)
        for s in task.scores:
            if s is None:
                unranked += step
            else:
                events[s] = events.get(s, zero) + step
    out: list[tuple[float | None, Any]] = [(math.inf, total)]
    for s in sorted(events, reverse=True):
        total -= events[s]
        out.append((s, total))
    out.append((None, total - unranked))
    return out


def crc_threshold(calibration: Calibration, alpha: float, *,
                  weights: Sequence[float] | None = None, weighting: str = "none",
                  on_small: str = "full_set", bound: float = LOSS_BOUND) -> Threshold:
    """lambda-hat of conformal risk control for ``alpha`` (see the module docstring)."""
    if not 0 < alpha < 1:
        raise ValueError("alpha must lie strictly between 0 and 1")
    tasks = calibration.tasks
    if weights is None:
        weights = [1.0] * len(tasks)
    if len(weights) != len(tasks):
        raise ValueError("one weight per calibration task")
    if any(w < 0 for w in weights):
        raise ValueError("weights must not be negative")
    need = minimum_n(alpha, bound)
    sum_w = math.fsum(weights)
    sum_w2 = math.fsum(w * w for w in weights)
    n_eff = (sum_w * sum_w / sum_w2) if sum_w2 else 0.0
    n = sum(1 for w in weights if w > 0)
    exact = all(w in (0.0, 1.0) for w in weights)
    if exact:
        ws: list[Any] = [Fraction(int(w)) for w in weights]
        zero: Any = Fraction(0)
        a: Any = Fraction(alpha)
        b: Any = Fraction(bound)
        total_w: Any = Fraction(n)

        def one(num: int, den: int) -> Any:
            return Fraction(num, den)

        def ok(value: Any) -> bool:
            return value <= a
    else:
        ws, zero, a, b, total_w = list(weights), 0.0, alpha, bound, sum_w

        def one(num: int, den: int) -> Any:
            return num / den

        def ok(value: Any) -> bool:
            return value <= a + TOLERANCE

    def make(lam: float | None, kind: str, loss_sum: Any | None) -> Threshold:
        if loss_sum is None or not total_w:
            return Threshold(lam, kind, None, None, n, round(n_eff, 6), need, weighting)
        corrected = (loss_sum + b) / (total_w + 1)
        return Threshold(lam, kind, float(corrected), float(loss_sum / total_w), n,
                         round(n_eff, 6), need, weighting)

    if not ok(b / (total_w + 1)):
        if on_small == "refuse":
            raise CalibrationTooSmall(
                f"conformal selection at alpha {alpha:g} needs at least {need} calibration "
                f"tasks with uniform weights (effective weight {float(total_w):g} given)")
        return make(None, "full_set_small_calibration", None)
    sweep = _sweep(tasks, ws, zero, one)
    for lam, loss_sum in sweep[:-1]:
        if ok((loss_sum + b) / (total_w + 1)):
            kind = "mandatory_only" if lam is not None and math.isinf(lam) else "calibrated"
            return make(lam, kind, loss_sum)
    return make(None, "full_set_infeasible", sweep[-1][1])


def conformal_members(pairs: Sequence[tuple[str, float | None]],
                      threshold: float | None) -> list[str]:
    """The rule ids at or above ``threshold`` (ties included), by score then rule id;
    ``None`` keeps every pair, unscored ones last (by rule id)."""
    scored = sorted(((rid, s) for rid, s in pairs if s is not None),
                    key=lambda item: (-item[1], item[0]))
    if threshold is None:
        return [rid for rid, _ in scored] + sorted(rid for rid, s in pairs if s is None)
    return [rid for rid, s in scored if s >= threshold]


def _age_days(at: datetime, when: datetime) -> float:
    return max(0.0, (at - when).total_seconds() / 86400.0)


def recency_weights(calibration: Calibration, at: datetime,
                    half_life_days: float) -> list[float]:
    """``2 ** (-age / half_life_days)`` per task, the age taken at ``at``."""
    return [2.0 ** (-_age_days(at, t.timestamp) / half_life_days) for t in calibration.tasks]


def window_weights(calibration: Calibration, at: datetime, window_days: float) -> list[float]:
    """1 for the tasks at most ``window_days`` old at ``at``, else 0."""
    return [1.0 if _age_days(at, t.timestamp) <= window_days else 0.0
            for t in calibration.tasks]


def weights_for(calibration: Calibration, params: ConformalParams,
                at: datetime | None = None) -> tuple[list[float] | None, datetime | None]:
    """The weights ``params`` ask for, taken at ``at`` (default: the latest calibration
    task), and the time used."""
    if params.weighting == "none":
        return None, None
    if at is None:
        at = max((t.timestamp for t in calibration.tasks), default=None)
        if at is None:
            return None, None
    if params.weighting == "recency":
        return recency_weights(calibration, at, params.half_life_days), at
    return window_weights(calibration, at, params.window_days), at


# --------------------------------------------------------------------------------------
# Scores of the base scorers and the calibration from a corpus.
# --------------------------------------------------------------------------------------

def base_method(spec: MethodSpec) -> MethodSpec:
    from adra.context.selection import conformal_base

    return conformal_base(spec)


def score_name(base: str, components: dict[str, str]) -> str:
    """The score the threshold reads for a base scorer."""
    if base == "bm25":
        return "bm25_score"
    if base == "hybrid":
        return "reciprocal_rank_after_rerank" if components.get("rerank") == "on" else \
            "fused_rrf_score"
    return "reciprocal_rank"


def candidate_score(candidate: RankedCandidate, name: str) -> float:
    if name == "bm25_score":
        return float(candidate.score)
    if name == "fused_rrf_score":
        fused = candidate.components.fused_score
        return float(fused if fused is not None else candidate.score)
    return 1.0 / candidate.rank


@dataclass(frozen=True)
class Scored:
    """The base ranking of one query reduced to M and the scored pool."""

    mandatory: tuple[RuleUnit, ...]
    mandatory_reasons: dict[str, str]
    pairs: tuple[tuple[str, float | None], ...]
    candidates: tuple[RankedCandidate, ...]
    score: str
    method: MethodRecord
    rules: dict[str, RuleUnit]


def score_pool(query: ContextQuery, rules: Sequence[RuleUnit], spec: MethodSpec,
               settings: ContextSettings, *, ranking: Ranking | None = None) -> Scored:
    """Rank the scope-gated pool with the base scorer of ``spec`` and score each unit.
    ``ranking`` reuses a ranking of the same query, rules and base method (the harness
    ranks each task once per method)."""
    from adra.context.selection import rank

    base = base_method(spec)
    if ranking is None:
        ranking = rank(query, rules, base, settings)
    name = score_name(base.name, ranking.method.components)
    gated = base.scope_layer or base.name == "scope_table"
    taken = {r.id for r in ranking.mandatory}
    if gated:
        decision = decide(query, rules)
        pool = [r.id for r in rules if r.id not in taken
                and decision.matches[r.id].status != "fails"]
    else:
        pool = [r.id for r in rules]
    ranked = {c.rule_id: candidate_score(c, name) for c in ranking.candidates}
    pairs = tuple((rid, ranked.get(rid)) for rid in pool)
    return Scored(ranking.mandatory, ranking.mandatory_reasons, pairs, ranking.candidates,
                  name, ranking.method, ranking.rules)


def calibration_task(task: ContextTask, scored: Scored) -> CalibrationTask:
    applicable = {a.rule_id for a in task.applicable}
    mandatory = {r.id for r in scored.mandatory}
    scores = tuple(s for rid, s in scored.pairs if rid in applicable)
    return CalibrationTask(task_id=task.id, timestamp=task.timestamp,
                           incident_group=task.incident_group, scores=scores,
                           n_applicable=len(applicable),
                           mandatory_hits=len(applicable & mandatory))


def default_calibration_tasks(corpus: Corpus) -> tuple[ContextTask, ...]:
    """The training side of the grouped temporal split at the manifest's cutoff."""
    from adra.context.evaluate import temporal_split

    if corpus.manifest is None or corpus.manifest.split_cutoff is None or not corpus.tasks:
        return ()
    return temporal_split(corpus.tasks, corpus.rules, corpus.manifest.split_cutoff).train


def calibrate(corpus: Corpus, spec: MethodSpec, settings: ContextSettings | None = None, *,
              tasks: Sequence[ContextTask] | None = None,
              source: str | None = None) -> Calibration:
    """Score the calibration tasks of ``corpus`` with the base scorer of ``spec``; each
    task is answered over the rules as of its timestamp."""
    settings = settings or ContextSettings()
    chosen = tuple(tasks) if tasks is not None else default_calibration_tasks(corpus)
    if not chosen:
        raise ValueError("conformal selection needs calibration tasks: a corpus with tasks "
                         "and a split cutoff, or tasks given to calibrate()")
    base = base_method(spec)
    items = []
    name = ""
    for task in chosen:
        scored = score_pool(task.query, corpus.rules_as_of(task.timestamp), spec, settings)
        name = scored.score
        items.append(calibration_task(task, scored))
    if source is None:
        source = DEFAULT_SOURCE if tasks is None else f"{len(chosen)} given tasks"
    return Calibration(tasks=tuple(items), base=base.name, score=name, source=source)


def threshold_for(calibration: Calibration, params: ConformalParams,
                  at: datetime | None = None) -> tuple[Threshold, datetime | None]:
    weights, when = weights_for(calibration, params, at)
    th = crc_threshold(calibration, params.alpha, weights=weights, weighting=params.weighting,
                       on_small=params.on_small_calibration)
    return th, when


def conformal_record(params: ConformalParams, calibration: Calibration, threshold: Threshold,
                     at: datetime | None) -> ConformalRecord:
    return ConformalRecord(
        alpha=params.alpha, base=params.base, score=calibration.score,
        weighting=params.weighting,
        half_life_days=params.half_life_days if params.weighting == "recency" else None,
        window_days=params.window_days if params.weighting == "window" else None,
        reference_time=at, n=threshold.n, n_effective=threshold.n_effective,
        minimum_n=threshold.minimum_n, lambda_hat=threshold.record_value, kind=threshold.kind,
        corrected_risk=threshold.corrected_risk, empirical_risk=threshold.empirical_risk,
        loss_bound=LOSS_BOUND, calibration=calibration.source,
        on_small_calibration=params.on_small_calibration)


def _member_reason(threshold: Threshold, score: float | None, base_reason: str) -> str:
    lam = threshold.record_value
    if lam is not None and score is not None:
        return f"score {score:.6g} >= lambda-hat {lam:.6g}; {base_reason}"
    return f"full candidate pool ({threshold.kind}); {base_reason}"


def select_conformal(query: ContextQuery, corpus: Corpus | Sequence[RuleUnit],
                     spec: MethodSpec, settings: ContextSettings | None = None, *,
                     calibration: Calibration | None = None) -> ContextSelection:
    """The conformal selection of ``query`` (``select`` with the ``conformal`` method)."""
    from adra.context.preflight import preflight

    settings = settings or ContextSettings()
    params = spec.conformal or ConformalParams()
    if calibration is None:
        if not isinstance(corpus, Corpus):
            raise ValueError("conformal selection needs a calibration: pass calibration= "
                             "(see adra.context.conformal.calibrate) or a corpus with tasks")
        calibration = calibrate(corpus, spec, settings)
    if calibration.base != params.base:
        raise ValueError(f"the calibration was made with the {calibration.base} scorer, the "
                         f"method asks for {params.base}")
    threshold, at = threshold_for(calibration, params)
    rules = as_rules(corpus)
    scored = score_pool(query, rules, spec, settings)
    if scored.score != calibration.score:
        raise ValueError(f"the calibration reads {calibration.score}, this ranking gives "
                         f"{scored.score}")
    members = conformal_members(scored.pairs, threshold.lambda_hat)
    mandatory_ids = [r.id for r in scored.mandatory]
    estimator = settings.estimator
    out = preflight(query, rules, mandatory_ids, members, estimator,
                    budget=query.budget_tokens)
    by_score = dict(scored.pairs)
    candidates = {c.rule_id: c for c in scored.candidates}
    ranks = {rid: i for i, rid in enumerate(members, start=1)}

    def tokens(rule_id: str) -> int:
        return estimator.count(render_unit(scored.rules[rule_id]))

    mandatory = tuple(MandatoryUnit(rule_id=r.id, tokens=tokens(r.id),
                                    reason=scored.mandatory_reasons[r.id])
                      for r in scored.mandatory)
    selected = []
    for unit in out.delivered:
        if unit.compressed:
            continue
        if unit.mandatory:
            selected.append(SelectedUnit(rule_id=unit.rule_id, tokens=unit.tokens,
                                         mandatory=True,
                                         reason=scored.mandatory_reasons[unit.rule_id]))
        else:
            base_reason = candidates[unit.rule_id].reason if unit.rule_id in candidates \
                else "in the scope-gated pool, not ranked by the base"
            selected.append(SelectedUnit(
                rule_id=unit.rule_id, tokens=unit.tokens, mandatory=False,
                rank=ranks[unit.rule_id],
                reason=_member_reason(threshold, by_score.get(unit.rule_id), base_reason)))
    params_record = dict(scored.method.parameters)
    params_record.update(base=params.base, alpha=params.alpha, weighting=params.weighting)
    components = dict(scored.method.components)
    components.update(conformal="on", preflight="on")
    method = MethodRecord(name="conformal", parameters=params_record, components=components,
                          omitted=scored.method.omitted)
    record = out.record
    total = sum(u.tokens for u in out.delivered)
    if record.outcome == "fits":
        lam = threshold.record_value
        cut = f"lambda-hat {lam:.6g}" if lam is not None else threshold.kind
        reason = (f"{len(mandatory)} mandatory and {len(members)} conformal units (alpha "
                  f"{params.alpha:g}, {cut}) in {total} of {query.budget_tokens} tokens")
    else:
        reason = record.reason
    return ContextSelection(
        query=query, status="selected" if record.outcome == "fits" else "fail_closed",
        reason=reason, method=method, mandatory=mandatory, candidates=scored.candidates,
        selected=tuple(selected), dropped=(), budget_tokens=query.budget_tokens,
        total_tokens=total, mandatory_tokens=sum(m.tokens for m in mandatory),
        estimator=estimator_record(estimator),
        corpus=corpus.ref() if isinstance(corpus, Corpus) else None,
        conformal=conformal_record(params, calibration, threshold, at),
        preflight=record, compressed=out.compressed)


__all__ = [
    "LOSS_BOUND",
    "Calibration",
    "CalibrationTask",
    "CalibrationTooSmall",
    "Scored",
    "Threshold",
    "calibrate",
    "calibration_task",
    "conformal_members",
    "conformal_record",
    "crc_threshold",
    "default_calibration_tasks",
    "minimum_n",
    "recency_weights",
    "score_pool",
    "select_conformal",
    "task_loss",
    "threshold_for",
    "weights_for",
    "window_weights",
]
