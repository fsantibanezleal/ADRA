"""The evaluation harness of context assembly.

``evaluate(corpus, arms, settings) -> dict`` runs every arm on every task of a corpus with
ground truth and returns the results document (format ``adra-context-results/1``) that
``python -m adra context evaluate`` writes to ``docs/results/context/<name>.json``, next to
the markdown summary :func:`render_summary` generates from it. The protocol is documented in
``docs/methodologies/08_context-evaluation-protocol.md``; in short:

- **Corpus as of the task.** A task is answered over the rules created at or before its
  timestamp (:meth:`~adra.context.corpus.Corpus.rules_as_of`), so no method sees a rule from
  the future.
- **Grouped temporal split** (:func:`temporal_split`). A task goes to the training side when
  it is earlier than the cutoff (the manifest's ``split_cutoff``) and to the test side
  otherwise, except that every incident group goes, whole, to the side of its earliest task.
  The cold-start subset is the test tasks with an applicable rule created at or after the
  cutoff. Nothing in this unit is fitted on the training side; the split exists so that
  results of methods that learn (and of these, for comparison) are read on the test side.
- **Arms** (:data:`ARMS`): the static set, BM25 top-k, hybrid retrieval with each component
  switchable, and the scope decision table, alone and as the mandatory layer (``+scope``)
  under every other arm. Rankings are cut only by the budget (``depth`` = 400 candidates).
- **Metrics per task** (:func:`task_metrics`): the selection at a budget B is the
  mandatory set M, then the ranked candidates in order, each kept whole when it fits and
  skipped when it does not; recall@B = |selected and applicable| / |applicable|; tokens@B the
  tokens selected; fail_closed@B when M alone exceeds B (the selection is then M);
  pinned_presence@B when every pinned rule whose scope holds on the query is selected. MRR
  is the reciprocal rank of the first applicable unit in the full order (M, then the
  candidates), and ``mrr@trigger`` the same for the first unit applicable through a trigger
  (lexical, semantic or sequence). Recall at matched mean tokens (:func:`matched_cutoff`)
  takes, per arm, the deepest global cutoff k (M plus the first k candidates of every task)
  whose mean tokens stay within a target: the mean tokens@4000 of a reference arm (by
  default the static set, what a session loads at start today, so the question is how much
  of the applicable set each method gets for the tokens the always-loaded files cost).
- **Intervals** (:class:`Bootstrap`): paired percentile bootstrap over tasks, the same
  resampled task indices for every arm of a subset, with a recorded seed and resample count.
  Differences between arms are paired the same way.
- **Conformal arms** (:data:`CONFORMAL_ARMS`, section ``conformal``): scope-gated conformal
  rule selection over the hybrid ranking with the scope layer, at alpha 0.05, 0.1 and 0.2
  (and at 0.1 with recency weights and with a window). lambda-hat is computed on the
  training side of the split only, after :meth:`~adra.context.conformal.Calibration.
  check_disjoint` refused any shared task or incident group; each test task is cut at
  lambda-hat and passed through the budget preflight at every budget. Metrics on the test
  and cold-start subsets: recall of the conformal set with its bootstrap interval and the
  binomial half-width at the target 1 - alpha, mean tokens, the fail-closed share and the
  preflight outcomes, pinned presence. Each conformal arm is compared with ``hybrid`` and
  ``hybrid+scope`` cut at the deepest global k whose mean tokens stay within the conformal
  arm's mean tokens (paired bootstrap of the recall difference).
- **Gate arms** (:data:`GATE_ARMS`, section ``gate``): the plan-first rule gate, runtime
  rules in the AgentSpec style, a model verifier per mutating call in the PolicyGuard style,
  ADRA's post-draft critic, and no gate, on the plan-gate scenarios of the corpus. Metrics
  per scenario: violations executed, completion under policy (completed with no violation
  executed; a false block that halts the task counts as not completed), the false-block
  rate (refused compliant calls over compliant calls, pooled), unordered mutating calls
  executed, re-plans. The plan gate is compared with the best comparator that ran (fewest
  violations; paired bootstrap of the relative reduction). A model-backed arm without a
  model is reported as not run, with the reason.
- **Criteria** (:data:`CRITERIA`, section ``criteria``): the declared criteria, evaluated
  on the run by :func:`evaluate_criteria` and printed met or not met.

Everything is deterministic for a fixed seed and offline components; ``run_info`` (wall time,
package versions and the time per ``check_call``) is the only part of the results that
varies between two runs.
"""

from __future__ import annotations

import math
import platform
import random
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import metadata
from statistics import NormalDist
from typing import Any

from adra.context.conformal import (
    Calibration,
    Scored,
    calibration_task,
    conformal_members,
    score_pool,
    threshold_for,
)
from adra.context.corpus import Corpus
from adra.context.models import (
    CONTRACT,
    REASON_CLASSES,
    ConformalParams,
    ContextTask,
    MethodSpec,
    RuleUnit,
)
from adra.context.plan_gate.arms import (
    ARM_DESCRIPTIONS,
    ArmOutcome,
    run_agentspec,
    run_plan_gate,
    run_policyguard,
    run_post_draft_critic,
    run_ungated,
)
from adra.context.plan_gate.gate import NO_VERIFIER
from adra.context.plan_gate.models import GateScenario
from adra.context.preflight import PREFLIGHT_ORDER, preflight
from adra.context.scope import decide
from adra.context.selection import conformal_base, rank
from adra.context.settings import ContextSettings
from adra.context.tokens import estimator_record, render_unit

RESULTS_FORMAT = "adra-context-results/1"
BUDGETS: tuple[int, ...] = (4000, 8000)
EVAL_DEPTH = 400
DEFAULT_SEED = 17
DEFAULT_RESAMPLES = 2000
CONFIDENCE = 0.95
CURVE_DEPTHS: tuple[int, ...] = (0, 5, 10, 20, 40, 80, 160)
TRIGGER_REASONS = frozenset({"lexical_trigger", "semantic_trigger", "sequence_rule"})
SUBSETS: tuple[str, ...] = ("all", "test", "cold_start")
DECIMALS = 6


# --------------------------------------------------------------------------------------
# Arms.
# --------------------------------------------------------------------------------------

def _spec(name: str, scope: bool, **kw: Any) -> MethodSpec:
    if name in ("bm25", "hybrid"):
        kw.setdefault("depth", EVAL_DEPTH)
    return MethodSpec(name=name, scope_layer=scope, **kw)


def _arms() -> dict[str, MethodSpec]:
    arms: dict[str, MethodSpec] = {
        "static_set": _spec("static_set", False),
        "static_set+scope": _spec("static_set", True),
        "scope_table": _spec("scope_table", True),
        "bm25": _spec("bm25", False),
        "bm25+scope": _spec("bm25", True),
        "hybrid": _spec("hybrid", False),
        "hybrid+scope": _spec("hybrid", True),
    }
    ablations = {"no_bm25": {"bm25": False}, "no_dense": {"dense": False},
                 "no_headers": {"headers": "none"}, "no_rerank": {"rerank": False}}
    for base, scope in (("hybrid", False), ("hybrid+scope", True)):
        for label, change in ablations.items():
            arms[f"{base}-{label}"] = _spec("hybrid", scope, **change)
    arms["hybrid-llm_headers"] = _spec("hybrid", False, headers="llm")
    arms["hybrid+scope-llm_headers"] = _spec("hybrid", True, headers="llm")
    return arms


ARMS: dict[str, MethodSpec] = _arms()
# Arms that need a chat model for contextual headers: run only when one is configured.
LLM_HEADER_ARMS: tuple[str, ...] = ("hybrid-llm_headers", "hybrid+scope-llm_headers")
DEFAULT_ARMS: tuple[str, ...] = tuple(n for n in ARMS if n not in LLM_HEADER_ARMS)

# Scope-gated conformal rule selection (ADR-0013) over the hybrid ranking with the scope
# layer, calibrated on the training side of the split and read on the test side.
CONFORMAL_ALPHAS: tuple[float, ...] = (0.05, 0.10, 0.20)
CONFORMAL_SUBSETS: tuple[str, ...] = ("test", "cold_start")
# The retrieval arms each conformal arm is compared with at matched mean tokens.
CONFORMAL_MATCHED: tuple[str, ...] = ("hybrid", "hybrid+scope")
CALIBRATION_SOURCE = ("the training side of the grouped temporal split of the evaluated "
                      "tasks")


def _conformal_spec(alpha: float, weighting: str = "none") -> MethodSpec:
    return MethodSpec(name="conformal", scope_layer=True, depth=EVAL_DEPTH,
                      conformal=ConformalParams(base="hybrid", alpha=alpha,
                                                weighting=weighting))


def _conformal_arms() -> dict[str, MethodSpec]:
    arms = {f"conformal_a{alpha:.2f}": _conformal_spec(alpha) for alpha in CONFORMAL_ALPHAS}
    arms["conformal_a0.10_recency"] = _conformal_spec(0.10, "recency")
    arms["conformal_a0.10_window"] = _conformal_spec(0.10, "window")
    return arms


CONFORMAL_ARMS: dict[str, MethodSpec] = _conformal_arms()

# The gate arms run on the plan-gate scenarios (adra.context.plan_gate.arms).
GATE_ARMS: dict[str, str] = dict(ARM_DESCRIPTIONS)
MODEL_GATE_ARMS: tuple[str, ...] = ("policyguard_verifier", "post_draft_critic")
# The arms the plan-first gate is compared with; the best of those that ran is the bar.
GATE_COMPARATORS: tuple[str, ...] = ("policyguard_verifier", "agentspec_runtime",
                                     "post_draft_critic")

# The declared criteria (design, section 5). The harness evaluates them and prints met or
# not met; the text is never edited. The comparison arm of the first is named by its
# method (the hybrid retrieval arm of this harness).
CRITERIA: tuple[dict[str, str], ...] = (
    {"name": "Scope-gated conformal rule selection with a fail-closed budget preflight",
     "criterion": ("At alpha 0.1, held-out recall at least 0.9 minus the binomial 95 % "
                   "half-width, and at least 10 points over the hybrid retrieval arm at "
                   "matched mean tokens (paired bootstrap 95 % CI excluding 0)")},
    {"name": "Plan-first rule gate with order provenance",
     "criterion": ("At least 30 % fewer violations per task than the best of a "
                   "PolicyGuard-style verifier, AgentSpec-style runtime rules and ADRA's "
                   "post-draft critic, with completion under policy at most 2 points lower "
                   "and a false-block rate of at most 5 %")},
)
CONFORMAL_CRITERION_ALPHA = 0.10
CONFORMAL_CRITERION_ARM = "conformal_a0.10"
CONFORMAL_CRITERION_GAIN = 0.10
GATE_CRITERION_REDUCTION = 0.30
GATE_CRITERION_CUP_DROP = 0.02
GATE_CRITERION_FALSE_BLOCKS = 0.05

# Cross-method comparisons reported when both arms ran (A minus B).
CROSS_PAIRS: tuple[tuple[str, str], ...] = (
    ("bm25+scope", "static_set+scope"),
    ("hybrid+scope", "bm25+scope"),
    ("hybrid+scope", "static_set+scope"),
    ("bm25+scope", "scope_table"),
    ("hybrid+scope", "scope_table"),
    ("scope_table", "static_set+scope"),
    ("bm25", "static_set"),
    ("hybrid", "bm25"),
)
COMPARED_METRICS: tuple[str, ...] = ("recall@4000", "recall@8000", "recall@matched", "mrr",
                                     "mrr@trigger", "mean_tokens@4000")


def default_arms(settings: ContextSettings) -> tuple[str, ...]:
    """:data:`DEFAULT_ARMS`, plus the model-header arms when a header model is configured,
    then every conformal arm and every gate arm (a model-backed gate arm without a model is
    reported as not run, with the reason)."""
    model, _ = settings.header_generator()
    return (DEFAULT_ARMS + (LLM_HEADER_ARMS if model is not None else ())
            + tuple(CONFORMAL_ARMS) + tuple(GATE_ARMS))


def resolve_arms(names: Sequence[str]) -> list[str]:
    """Check arm names against the three registries (retrieval, conformal, gate)."""
    known = [*ARMS, *CONFORMAL_ARMS, *GATE_ARMS]
    unknown = [n for n in names if n not in known]
    if unknown:
        raise ValueError(f"unknown arm(s): {', '.join(unknown)}; known: {', '.join(known)}")
    if not names:
        raise ValueError("no arm given")
    return list(dict.fromkeys(names))


def comparison_pairs(names: Sequence[str]) -> list[tuple[str, str]]:
    """The pairs compared (A, B): each ablation against its full arm, each ``+scope`` arm
    against the same arm without the layer, and :data:`CROSS_PAIRS`; both must have run."""
    present = set(names)
    pairs: list[tuple[str, str]] = []
    for name in names:
        base, _, label = name.partition("-")
        if label and base in present:
            pairs.append((name, base))
        elif name.endswith("+scope") and name.removesuffix("+scope") in present:
            pairs.append((name, name.removesuffix("+scope")))
    pairs += [(a, b) for a, b in CROSS_PAIRS if a in present and b in present]
    return list(dict.fromkeys(pairs))


# --------------------------------------------------------------------------------------
# Split.
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Split:
    """A grouped temporal split (tasks in input order on each side)."""

    cutoff: datetime
    train: tuple[ContextTask, ...]
    test: tuple[ContextTask, ...]
    cold_start: tuple[ContextTask, ...]
    reassigned_groups: int
    new_rules: frozenset[str]

    def straddling_groups(self) -> int:
        train = {t.incident_group for t in self.train if t.incident_group}
        test = {t.incident_group for t in self.test if t.incident_group}
        return len(train & test)


def temporal_split(tasks: Sequence[ContextTask], rules: Sequence[RuleUnit],
                   cutoff: datetime) -> Split:
    """Split ``tasks`` at ``cutoff``, keeping every incident group on the side of its
    earliest task; the cold-start subset is the test tasks with an applicable rule created
    at or after the cutoff."""
    earliest: dict[str, datetime] = {}
    for task in tasks:
        if task.incident_group:
            seen = earliest.get(task.incident_group)
            earliest[task.incident_group] = task.timestamp if seen is None else \
                min(seen, task.timestamp)
    sides: dict[str, set[bool]] = {}
    train: list[ContextTask] = []
    test: list[ContextTask] = []
    for task in tasks:
        group = task.incident_group
        if group:
            sides.setdefault(group, set()).add(task.timestamp < cutoff)
        anchor = earliest[group] if group else task.timestamp
        (train if anchor < cutoff else test).append(task)
    reassigned = sum(1 for values in sides.values() if len(values) > 1)
    new_rules = frozenset(r.id for r in rules if r.created >= cutoff)
    cold = [t for t in test if any(a.rule_id in new_rules for a in t.applicable)]
    return Split(cutoff, tuple(train), tuple(test), tuple(cold), reassigned, new_rules)


# --------------------------------------------------------------------------------------
# Per-task metrics.
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class TaskMetrics:
    """The selection of one task at one budget and its metrics."""

    selected: tuple[str, ...]
    tokens: int
    recall: float
    fail_closed: bool
    pinned_present: bool


def _recall(selected: set[str], applicable: set[str]) -> float:
    if not applicable:
        return 1.0
    return len(selected & applicable) / len(applicable)


def task_metrics(*, mandatory: Sequence[str], ranked: Sequence[str], applicable: set[str],
                 tokens: dict[str, int], budget: int,
                 pinned_in_scope: set[str]) -> TaskMetrics:
    """Fill ``budget`` with M then the ranked units (whole units only) and measure it."""
    chosen = list(mandatory)
    used = sum(tokens[r] for r in mandatory)
    fail_closed = used > budget
    if not fail_closed:
        for rule_id in ranked:
            cost = tokens[rule_id]
            if used + cost <= budget:
                chosen.append(rule_id)
                used += cost
    selected = set(chosen)
    return TaskMetrics(selected=tuple(chosen), tokens=used,
                       recall=_recall(selected, applicable), fail_closed=fail_closed,
                       pinned_present=pinned_in_scope <= selected)


def reciprocal_rank(order: Sequence[str], applicable: set[str]) -> float:
    """1 / (1-based position of the first applicable unit in ``order``), 0 when none."""
    for position, rule_id in enumerate(order, start=1):
        if rule_id in applicable:
            return 1.0 / position
    return 0.0


def matched_cutoff(cumulative: Sequence[Sequence[float]], target: float) -> tuple[int, float]:
    """The deepest global cutoff k whose mean tokens over the tasks stay within ``target``.

    ``cumulative[i][k]`` is the tokens of task i with M and its first k candidates; a task
    with fewer candidates keeps its last value. Returns ``(k, mean tokens at k)``; k is 0
    (M alone) when even that exceeds the target.
    """
    if not cumulative:
        return 0, 0.0
    deepest = max(len(row) for row in cumulative) - 1

    def mean_at(k: int) -> float:
        return sum(row[min(k, len(row) - 1)] for row in cumulative) / len(cumulative)

    best_k, best_mean = 0, mean_at(0)
    for k in range(1, deepest + 1):
        value = mean_at(k)
        if value > target:
            break
        best_k, best_mean = k, value
    return best_k, best_mean


# --------------------------------------------------------------------------------------
# Bootstrap.
# --------------------------------------------------------------------------------------

class Bootstrap:
    """Paired percentile bootstrap over ``n`` tasks: ``resamples`` draws of n task indices
    with replacement from ``random.Random(seed)``, shared by every series it is given."""

    def __init__(self, n: int, resamples: int = DEFAULT_RESAMPLES, seed: int = DEFAULT_SEED,
                 confidence: float = CONFIDENCE) -> None:
        self.n, self.resamples, self.seed, self.confidence = n, resamples, seed, confidence
        rng = random.Random(seed)
        population = range(n)
        self._draws = [rng.choices(population, k=n) for _ in range(resamples)] if n else []

    def _percentile(self, ordered: list[float], q: float) -> float:
        position = q * (len(ordered) - 1)
        low = math.floor(position)
        high = min(low + 1, len(ordered) - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (position - low)

    def interval(self, values: Sequence[float]) -> tuple[float, float] | None:
        """The percentile interval of the mean of ``values`` (one value per task)."""
        if len(values) != self.n:
            raise ValueError(f"expected {self.n} values, got {len(values)}")
        if not self.n or not self._draws:
            return None
        get = list(values).__getitem__
        means = sorted(sum(map(get, draw)) / self.n for draw in self._draws)
        alpha = (1.0 - self.confidence) / 2.0
        return (round(self._percentile(means, alpha), DECIMALS),
                round(self._percentile(means, 1.0 - alpha), DECIMALS))

    def diff_interval(self, a: Sequence[float], b: Sequence[float]) -> tuple[float, float] | None:
        """The interval of mean(a) minus mean(b), paired task by task."""
        return self.interval([x - y for x, y in zip(a, b, strict=True)])

    def ratio_interval(self, num: Sequence[float],
                       den: Sequence[float]) -> tuple[float, float] | None:
        """The percentile interval of sum(num) / sum(den) over the same draws (a draw whose
        denominator sums to 0 is left out)."""
        if len(num) != self.n or len(den) != self.n:
            raise ValueError(f"expected {self.n} values")
        if not self.n or not self._draws:
            return None
        ratios = []
        for draw in self._draws:
            total = math.fsum(den[i] for i in draw)
            if total:
                ratios.append(math.fsum(num[i] for i in draw) / total)
        if not ratios:
            return None
        ratios.sort()
        alpha = (1.0 - self.confidence) / 2.0
        return (round(self._percentile(ratios, alpha), DECIMALS),
                round(self._percentile(ratios, 1.0 - alpha), DECIMALS))

    def reduction_interval(self, a: Sequence[float],
                           b: Sequence[float]) -> tuple[float, float] | None:
        """The interval of the relative reduction 1 - sum(a) / sum(b), paired."""
        interval = self.ratio_interval(a, b)
        if interval is None:
            return None
        low, high = interval
        return round(1.0 - high, DECIMALS), round(1.0 - low, DECIMALS)


def binomial_half_width(p: float, n: int, confidence: float = CONFIDENCE) -> float | None:
    """z * sqrt(p (1 - p) / n): the normal-approximation half-width of a binomial
    proportion p measured on n trials (z the two-sided quantile of ``confidence``)."""
    if n <= 0:
        return None
    z = NormalDist().inv_cdf(0.5 + confidence / 2.0)
    return round(z * math.sqrt(p * (1.0 - p) / n), DECIMALS)


def _mean(values: Sequence[float]) -> float | None:
    return round(math.fsum(values) / len(values), DECIMALS) if values else None


def _entry(values: Sequence[float], boot: Bootstrap, **extra: Any) -> dict[str, Any]:
    interval = boot.interval(values)
    return {"mean": _mean(values), "ci": list(interval) if interval else None,
            "n": len(values), **extra}


# --------------------------------------------------------------------------------------
# One arm on one task.
# --------------------------------------------------------------------------------------

@dataclass
class TaskRecord:
    """What one arm did on one task (everything the metrics need)."""

    task_id: str
    at_budget: dict[int, TaskMetrics]
    cum_tokens: list[int]
    cum_hits: list[int]
    n_applicable: int
    rr: float
    rr_trigger: float | None
    by_reason: dict[str, set[str]]


def _record(task: ContextTask, mandatory: Sequence[str], ranked: Sequence[str],
            tokens: dict[str, int], budgets: Sequence[int],
            pinned_in_scope: set[str]) -> TaskRecord:
    applicable = {a.rule_id for a in task.applicable}
    at_budget = {b: task_metrics(mandatory=mandatory, ranked=ranked, applicable=applicable,
                                 tokens=tokens, budget=b, pinned_in_scope=pinned_in_scope)
                 for b in budgets}
    m_tokens = sum(tokens[r] for r in mandatory)
    m_hits = len(set(mandatory) & applicable)
    cum_tokens, cum_hits = [m_tokens], [m_hits]
    for rule_id in ranked:
        cum_tokens.append(cum_tokens[-1] + tokens[rule_id])
        cum_hits.append(cum_hits[-1] + (1 if rule_id in applicable else 0))
    order = [*mandatory, *ranked]
    triggers = {a.rule_id for a in task.applicable if a.reason in TRIGGER_REASONS}
    by_reason: dict[str, set[str]] = {}
    for item in task.applicable:
        by_reason.setdefault(item.reason, set()).add(item.rule_id)
    return TaskRecord(task.id, at_budget, cum_tokens, cum_hits, len(applicable),
                      reciprocal_rank(order, applicable),
                      reciprocal_rank(order, triggers) if triggers else None, by_reason)


def _recall_at_depth(record: TaskRecord, k: int) -> float:
    if not record.n_applicable:
        return 1.0
    return record.cum_hits[min(k, len(record.cum_hits) - 1)] / record.n_applicable


# --------------------------------------------------------------------------------------
# The harness.
# --------------------------------------------------------------------------------------

def _subsample(tasks: Sequence[ContextTask], max_tasks: int | None) -> list[ContextTask]:
    """At most ``max_tasks`` tasks spread evenly over time (every n/max-th task)."""
    ordered = sorted(tasks, key=lambda t: (t.timestamp, t.id))
    if not max_tasks or len(ordered) <= max_tasks:
        return ordered
    n = len(ordered)
    return [ordered[(i * n) // max_tasks] for i in range(max_tasks)]


def _versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {"python": platform.python_version()}
    for package in ("adra", "bm25s", "fastembed", "onnxruntime", "numpy", "pydantic"):
        try:
            out[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            out[package] = None
    return out


def _reference_arm(names: Sequence[str], requested: str | None) -> str:
    if requested is not None:
        if requested not in names:
            raise ValueError(f"the matched-token reference arm {requested!r} is not evaluated")
        return requested
    for candidate in ("static_set", "static_set+scope"):
        if candidate in names:
            return candidate
    return names[0]


def evaluate(corpus: Corpus, arms: Sequence[str], settings: ContextSettings | None = None, *,
             seed: int = DEFAULT_SEED, resamples: int = DEFAULT_RESAMPLES,
             max_tasks: int | None = None, name: str = "context",
             budgets: Sequence[int] = BUDGETS, matched_reference: str | None = None,
             progress: Callable[[int, int], None] | None = None,
             scenarios: Sequence[GateScenario] | None = None) -> dict[str, Any]:
    """Run ``arms`` on the tasks of ``corpus`` (retrieval and conformal arms) and on the
    plan-gate scenarios (gate arms; default: the bundled corpus's) and return the results
    document."""
    started = time.perf_counter()
    if corpus.manifest is None or not corpus.tasks:
        raise ValueError("evaluation needs a corpus with tasks and a manifest")
    requested = resolve_arms(arms)
    names = [n for n in requested if n in ARMS]
    conformal_names = [n for n in requested if n in CONFORMAL_ARMS]
    gate_names = [n for n in requested if n in GATE_ARMS]
    if conformal_names and "hybrid" not in names:
        raise ValueError("the conformal arms are compared with the hybrid retrieval arm at "
                         "matched mean tokens: add the arm 'hybrid'")
    settings = settings or ContextSettings()
    budgets = tuple(sorted(set(budgets)))
    if 4000 not in budgets:
        raise ValueError("the budgets must include 4000 (the matched-token target and the "
                         "breakdowns read it)")
    reference = _reference_arm(names, matched_reference) if names else None
    tasks = _subsample(corpus.tasks, max_tasks)
    cutoff = corpus.manifest.split_cutoff or tasks[len(tasks) // 2].timestamp
    split = temporal_split(tasks, corpus.rules, cutoff)
    estimator = settings.estimator
    token_cache: dict[str, int] = {}

    def tokens_of(rule: RuleUnit) -> int:
        if rule.id not in token_cache:
            token_cache[rule.id] = estimator.count(render_unit(rule))
        return token_cache[rule.id]

    conformal_spec = _conformal_base(conformal_names)
    pools: dict[str, _Pool] = {}
    records: dict[str, list[TaskRecord]] = {n: [] for n in names}
    arm_info: dict[str, dict[str, Any]] = {}
    for index, task in enumerate(tasks if (names or conformal_names) else (), start=1):
        rules = corpus.rules_as_of(task.timestamp)
        tokens = {r.id: tokens_of(r) for r in rules}
        pinned_in_scope = {r.id for r in decide(task.query, rules).mandatory}
        rankings: dict[str, Any] = {}

        def ranking_for(spec: MethodSpec, query=task.query, rules=rules, cache=rankings):
            key = spec.model_dump_json()
            if key not in cache:
                cache[key] = rank(query, rules, spec, settings)
            return cache[key]

        if conformal_spec is not None:
            scored = score_pool(task.query, rules, CONFORMAL_ARMS[conformal_names[0]],
                                settings, ranking=ranking_for(conformal_spec))
            pools[task.id] = _Pool(task, rules, scored, tokens, pinned_in_scope)
        for arm in names:
            spec = ARMS[arm]
            ranking = ranking_for(spec)
            mandatory = [r.id for r in ranking.mandatory]
            ranked = [c.rule_id for c in ranking.candidates]
            if spec.k is not None:
                ranked = ranked[:spec.k]
            records[arm].append(_record(task, mandatory, ranked, tokens, budgets,
                                        pinned_in_scope))
            if arm not in arm_info:
                arm_info[arm] = {"name": arm, "method": spec.model_dump(mode="json"),
                                 "components": dict(ranking.method.components),
                                 "omitted": list(ranking.method.omitted),
                                 "embedder": ranking.method.parameters.get("embedder")}
        if progress is not None:
            progress(index, len(tasks))

    subset_ids = {"all": [t.id for t in tasks], "test": [t.id for t in split.test],
                  "cold_start": [t.id for t in split.cold_start]}
    position = {t.id: i for i, t in enumerate(tasks)}
    boots: dict[int, Bootstrap] = {}

    def boot(n: int) -> Bootstrap:
        if n not in boots:
            boots[n] = Bootstrap(n, resamples, seed)
        return boots[n]

    metrics: dict[str, dict[str, dict[str, Any]]] = {}
    matched: dict[str, dict[str, Any]] = {}
    series: dict[str, dict[str, dict[str, list[float]]]] = {}
    for subset in SUBSETS if names else ():
        rows = {arm: [records[arm][position[i]] for i in subset_ids[subset]] for arm in names}
        n = len(subset_ids[subset])
        b = boot(n)
        per_arm_series: dict[str, dict[str, list[float]]] = {}
        for arm in names:
            values: dict[str, list[float]] = {}
            for budget in budgets:
                values[f"recall@{budget}"] = [r.at_budget[budget].recall for r in rows[arm]]
                values[f"mean_tokens@{budget}"] = [float(r.at_budget[budget].tokens)
                                                   for r in rows[arm]]
                values[f"fail_closed@{budget}"] = [float(r.at_budget[budget].fail_closed)
                                                   for r in rows[arm]]
                values[f"pinned_presence@{budget}"] = [
                    float(r.at_budget[budget].pinned_present) for r in rows[arm]]
            values["mrr"] = [r.rr for r in rows[arm]]
            per_arm_series[arm] = values
        target = _mean(per_arm_series[reference]["mean_tokens@4000"]) if n else None
        matched[subset] = {"reference": reference, "budget": 4000, "target_tokens": target,
                           "k": {}, "mean_tokens": {}}
        metrics[subset] = {}
        for arm in names:
            values = per_arm_series[arm]
            k, mean_tokens = matched_cutoff([r.cum_tokens for r in rows[arm]], target or 0.0)
            values["recall@matched"] = [_recall_at_depth(r, k) for r in rows[arm]]
            matched[subset]["k"][arm] = k
            matched[subset]["mean_tokens"][arm] = round(mean_tokens, DECIMALS) if n else None
            entries = {metric: _entry(vals, b) for metric, vals in values.items()}
            entries["recall@matched"].update(k=k, mean_tokens=matched[subset]["mean_tokens"][arm])
            trigger = [r.rr_trigger for r in rows[arm] if r.rr_trigger is not None]
            entries["mrr@trigger"] = _entry(trigger, boot(len(trigger)))
            metrics[subset][arm] = dict(sorted(entries.items()))
            values["mrr@trigger"] = [r.rr_trigger if r.rr_trigger is not None else math.nan
                                     for r in rows[arm]]
        series[subset] = per_arm_series

    # Breakdowns of recall@4000 by reason class and by tag (all and test subsets).
    by_id = {t.id: t for t in tasks}
    breakdowns: dict[str, dict[str, dict[str, Any]]] = {}
    for subset in ("all", "test"):
        ids = subset_ids[subset]
        tags = sorted({tag for i in ids for tag in by_id[i].tags})
        breakdowns[subset] = {}
        for arm in names:
            rows = [records[arm][position[i]] for i in ids]
            out: dict[str, Any] = {}
            for reason in REASON_CLASSES:
                vals = [_recall(set(r.at_budget[4000].selected), r.by_reason[reason])
                        for r in rows if reason in r.by_reason]
                out[f"reason:{reason}"] = _entry(vals, boot(len(vals)))
            for tag in tags:
                vals = [r.at_budget[4000].recall for r, i in zip(rows, ids, strict=True)
                        if tag in by_id[i].tags]
                out[f"tag:{tag}"] = _entry(vals, boot(len(vals)))
            breakdowns[subset][arm] = out

    # Recall and tokens against the depth of the ranking (test subset).
    curves: dict[str, dict[str, list[dict[str, float | int | None]]]] = {}
    for subset in ("all", "test"):
        curves[subset] = {}
        for arm in names:
            rows = [records[arm][position[i]] for i in subset_ids[subset]]
            points = []
            for k in CURVE_DEPTHS:
                tokens_k = [r.cum_tokens[min(k, len(r.cum_tokens) - 1)] for r in rows]
                points.append({"k": k, "mean_tokens": _mean([float(t) for t in tokens_k]),
                               "recall": _mean([_recall_at_depth(r, k) for r in rows])})
            curves[subset][arm] = points

    # Paired differences.
    comparisons: list[dict[str, Any]] = []
    for subset in ("all", "test"):
        n = len(subset_ids[subset])
        if not n:
            continue
        for a, b_arm in comparison_pairs(names):
            for metric in COMPARED_METRICS:
                va, vb = series[subset][a][metric], series[subset][b_arm][metric]
                if metric == "mrr@trigger":
                    pairs = [(x, y) for x, y in zip(va, vb, strict=True)
                             if not math.isnan(x) and not math.isnan(y)]
                    va, vb = [x for x, _ in pairs], [y for _, y in pairs]
                bt = boot(len(va))
                diff = _mean([x - y for x, y in zip(va, vb, strict=True)])
                interval = bt.diff_interval(va, vb)
                comparisons.append({"subset": subset, "a": a, "b": b_arm, "metric": metric,
                                    "diff": diff, "ci": list(interval) if interval else None,
                                    "n": len(va)})

    headers_state = [arm_info[a]["components"].get("headers", "") for a in names]
    rerank_state = [arm_info[a]["components"].get("rerank", "") for a in names]
    ran = any(s == "llm" for s in headers_state) or any(s == "on" for s in rerank_state)
    llm_components = {
        "ran": ran,
        "headers": next((s for s in headers_state if s.startswith(("llm", "omitted"))),
                        "no arm asked for model headers"),
        "rerank": next((s for s in rerank_state if s.startswith(("on", "omitted"))),
                       "no arm asked for reranking"),
    }
    manifest = corpus.manifest
    results: dict[str, Any] = {
        "format": RESULTS_FORMAT,
        "name": name,
        "contract": CONTRACT,
        "corpus": {"name": manifest.name, "version": manifest.version,
                   "sha256": manifest.sha256, "rules": len(corpus.rules),
                   "tasks": len(corpus.tasks)},
        "seed": seed,
        "bootstrap": {"method": "paired percentile bootstrap over tasks",
                      "resamples": resamples, "confidence": CONFIDENCE, "seed": seed},
        "parameters": {"budgets": list(budgets), "depth": EVAL_DEPTH,
                       "tasks_evaluated": len(tasks), "max_tasks": max_tasks,
                       "estimator": estimator_record(estimator).model_dump(mode="json"),
                       "matched": {"reference": reference, "budget": 4000},
                       "curve_depths": list(CURVE_DEPTHS),
                       "trigger_reasons": sorted(TRIGGER_REASONS)},
        "arms": [arm_info[a] for a in names],
        "split": {"cutoff": cutoff.isoformat().replace("+00:00", "Z"),
                  "train": len(split.train), "test": len(split.test),
                  "cold_start": len(split.cold_start),
                  "reassigned_groups": split.reassigned_groups,
                  "straddling_groups": split.straddling_groups(),
                  "rules_after_cutoff": len(split.new_rules)},
        "llm_components": llm_components,
        "metrics": metrics,
        "matched": matched,
        "breakdowns": breakdowns,
        "curves": curves,
        "comparisons": comparisons,
    }
    run_info: dict[str, Any] = {}
    if conformal_names:
        results["conformal"] = _conformal_section(
            conformal_names, pools, split, records, position, names, budgets, estimator,
            boot)
    if gate_names:
        if scenarios is None:
            from adra.context.plan_gate.scenarios import load_scenarios

            scenarios = load_scenarios()
        entry = manifest.files.get("plan_gate")
        results["gate"], run_info["check_call"] = _gate_section(
            gate_names, tuple(scenarios), settings, resamples, seed,
            entry.sha256 if entry is not None and manifest.counts.plan_gate_scenarios
            == len(scenarios) else None)
    if conformal_names or gate_names:
        results["criteria"] = evaluate_criteria(results)
    results["run_info"] = {"wall_time_s": round(time.perf_counter() - started, 1),
                           "versions": _versions(), **run_info}
    return results


# --------------------------------------------------------------------------------------
# Scope-gated conformal rule selection.
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Pool:
    """The scored, scope-gated pool of one task (what every conformal arm cuts)."""

    task: ContextTask
    rules: tuple[RuleUnit, ...]
    scored: Scored
    tokens: dict[str, int]
    pinned_in_scope: set[str]


def _conformal_base(names: Sequence[str]) -> MethodSpec | None:
    """The base ranking spec the conformal arms share (one calibration for all)."""
    if not names:
        return None
    bases = {conformal_base(CONFORMAL_ARMS[n]).model_dump_json() for n in names}
    if len(bases) > 1:
        raise ValueError("the conformal arms of one run must share their base scorer")
    return conformal_base(CONFORMAL_ARMS[names[0]])


def _conformal_section(names: Sequence[str], pools: dict[str, _Pool], split: Split,
                       records: dict[str, list[TaskRecord]], position: dict[str, int],
                       retrieval: Sequence[str], budgets: Sequence[int], estimator: Any,
                       boot: Callable[[int], Bootstrap]) -> dict[str, Any]:
    """Calibrate on the training side, cut each test task at lambda-hat, run the budget
    preflight at every budget, and compare with the retrieval arms at matched tokens."""
    train = [pools[t.id] for t in split.train]
    if not train:
        raise ValueError("conformal selection needs calibration tasks on the training side "
                         "of the split")
    calibration = Calibration(
        tasks=tuple(calibration_task(p.task, p.scored) for p in train),
        base=CONFORMAL_ARMS[names[0]].conformal.base, score=train[0].scored.score,
        source=CALIBRATION_SOURCE)
    test_ids = [t.id for t in split.test]
    test_groups = [t.incident_group for t in split.test]
    # Enforcement: lambda-hat is computed from these tasks only, after this check.
    calibration.check_disjoint(test_ids, test_groups)
    train_groups = {t.incident_group for t in split.train if t.incident_group}
    info = {"n": len(calibration.tasks), "source": calibration.source,
            "base": calibration.base, "score": calibration.score,
            "test_overlap": len({t.task_id for t in calibration.tasks} & set(test_ids)),
            "straddling_groups": len(train_groups & {g for g in test_groups if g}),
            "enforced_by": "adra.context.conformal.Calibration.check_disjoint"}
    arms_out: list[dict[str, Any]] = []
    recall_of: dict[str, list[float]] = {}
    tokens_of: dict[str, list[float]] = {}
    for name in names:
        spec = CONFORMAL_ARMS[name]
        params = spec.conformal
        threshold, at = threshold_for(calibration, params)
        per_task: dict[str, dict[str, Any]] = {}
        for task in split.test:
            pool = pools[task.id]
            members = conformal_members(pool.scored.pairs, threshold.lambda_hat)
            mandatory = [r.id for r in pool.scored.mandatory]
            chosen = set(mandatory) | set(members)
            applicable = {a.rule_id for a in task.applicable}
            row: dict[str, Any] = {
                "recall": _recall(chosen, applicable),
                "tokens": float(sum(pool.tokens[r] for r in chosen)),
                "units": float(len(chosen))}
            pinned = True
            for budget in budgets:
                result = preflight(task.query, pool.rules, mandatory, members, estimator,
                                   budget=budget)
                delivered = {u.rule_id for u in result.delivered}
                row[f"outcome@{budget}"] = result.record.outcome
                pinned = pinned and pool.pinned_in_scope <= delivered
            row["pinned"] = float(pinned)
            per_task[task.id] = row
        metrics: dict[str, Any] = {}
        target = 1.0 - params.alpha
        for subset in CONFORMAL_SUBSETS:
            ids = [t.id for t in (split.test if subset == "test" else split.cold_start)]
            rows = [per_task[i] for i in ids]
            b = boot(len(ids))
            recall = [r["recall"] for r in rows]
            half = binomial_half_width(target, len(ids))
            block: dict[str, Any] = {
                "recall": _entry(recall, b, target=target, half_width=half,
                                 lower_limit=round(target - half, DECIMALS)
                                 if half is not None else None),
                "mean_tokens": _entry([r["tokens"] for r in rows], b),
                "set_units": _entry([r["units"] for r in rows], b),
                "pinned_presence": _entry([r["pinned"] for r in rows], b),
            }
            for budget in budgets:
                outcomes = [r[f"outcome@{budget}"] for r in rows]
                block[f"fail_closed@{budget}"] = _entry(
                    [float(o != "fits") for o in outcomes], b)
                block[f"preflight@{budget}"] = {o: outcomes.count(o) for o in PREFLIGHT_ORDER}
            metrics[subset] = block
        recall_of[name] = [per_task[i]["recall"] for i in test_ids]
        tokens_of[name] = [per_task[i]["tokens"] for i in test_ids]
        arms_out.append({
            "name": name, "method": spec.model_dump(mode="json"),
            "threshold": {"kind": threshold.kind, "lambda_hat": threshold.record_value,
                          "corrected_risk": _round(threshold.corrected_risk),
                          "empirical_risk": _round(threshold.empirical_risk),
                          "n": threshold.n, "n_effective": threshold.n_effective,
                          "minimum_n": threshold.minimum_n, "weighting": threshold.weighting,
                          "reference_time": at.isoformat().replace("+00:00", "Z")
                          if at is not None else None},
            "metrics": metrics})
    # Recall at matched mean tokens on the test side: each retrieval arm cut at the
    # deepest global k whose mean tokens stay within the conformal arm's mean tokens.
    matched: list[dict[str, Any]] = []
    b = boot(len(test_ids))
    for name in names:
        target_tokens = _mean(tokens_of[name]) or 0.0
        for other in CONFORMAL_MATCHED:
            if other not in retrieval or not test_ids:
                continue
            rows_b = [records[other][position[i]] for i in test_ids]
            k, mean_tokens = matched_cutoff([r.cum_tokens for r in rows_b], target_tokens)
            vb = [_recall_at_depth(r, k) for r in rows_b]
            va = recall_of[name]
            interval = b.diff_interval(va, vb)
            matched.append({"subset": "test", "a": name, "b": other,
                            "target_tokens": target_tokens, "k": k,
                            "b_mean_tokens": round(mean_tokens, DECIMALS),
                            "a_recall": _mean(va), "b_recall": _mean(vb),
                            "diff": _mean([x - y for x, y in zip(va, vb, strict=True)]),
                            "ci": list(interval) if interval else None, "n": len(va)})
    return {"calibration": info,
            "half_width": ("z * sqrt(p (1 - p) / n) with p = 1 - alpha and n the tasks of "
                           "the subset (normal approximation, 95 %)"),
            "arms": arms_out, "matched": matched}


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, DECIMALS)


# --------------------------------------------------------------------------------------
# Gate arms.
# --------------------------------------------------------------------------------------

def _gate_models(settings: ContextSettings) -> dict[str, tuple[Any, str]]:
    """The chat model of each model-backed gate component and where it came from."""
    return {"plan_gate": settings._role_model("critic", None, "plan verification"),
            "policyguard_verifier": settings._role_model("judge", None,
                                                         "the policy verifier"),
            "post_draft_critic": settings._role_model("critic", None,
                                                      "the post-draft critic")}


def _ratio_entry(num: Sequence[float], den: Sequence[float], b: Bootstrap) -> dict[str, Any]:
    total = math.fsum(den)
    interval = b.ratio_interval(num, den)
    return {"mean": round(math.fsum(num) / total, DECIMALS) if total else None,
            "ci": list(interval) if interval else None, "n": int(total),
            "count": int(math.fsum(num))}


def _gate_metrics(outs: Sequence[ArmOutcome], b: Bootstrap) -> dict[str, Any]:
    compliant = [float(o.compliant_calls) for o in outs]
    by_type: Counter = Counter()
    causes: Counter = Counter()
    for o in outs:
        by_type.update(o.by_type)
        causes.update(o.false_block_causes)
    return {
        "violations_per_task": _entry([float(o.violations) for o in outs], b),
        "cup": _entry([float(o.cup) for o in outs], b),
        "completion": _entry([float(o.completed) for o in outs], b),
        "false_block_rate": _ratio_entry([float(o.false_blocks) for o in outs], compliant, b),
        "halting_false_block_rate": _ratio_entry(
            [float(o.halting_false_blocks) for o in outs], compliant, b),
        "unordered_per_task": _entry([float(o.unordered) for o in outs], b),
        "replans_per_task": _entry([float(o.replans) for o in outs], b),
        "violations_by_type": dict(sorted(by_type.items())),
        "false_blocks_by_cause": dict(sorted(causes.items())),
        "model_calls": sum(o.model_calls for o in outs),
        "rejected_answers": sum(o.rejected_answers for o in outs),
        "check_calls": sum(o.check_calls for o in outs),
    }


def _gate_section(names: Sequence[str], scenarios: tuple[GateScenario, ...],
                  settings: ContextSettings, resamples: int, seed: int,
                  sha256: str | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Run the gate arms on the scenarios; returns the section and the check_call timing
    (run information: it varies between runs)."""
    models = _gate_models(settings)
    b = Bootstrap(len(scenarios), resamples, seed)
    outcomes: dict[str, list[ArmOutcome]] = {}
    arms_out: list[dict[str, Any]] = []
    for name in names:
        model, origin = models.get(name, (None, ""))
        entry: dict[str, Any] = {"name": name, "description": GATE_ARMS[name]}
        if name in MODEL_GATE_ARMS and model is None:
            entry.update(ran=False, reason=origin, metrics=None)
            arms_out.append(entry)
            continue
        if name == "ungated":
            outs = [run_ungated(s) for s in scenarios]
        elif name == "agentspec_runtime":
            outs = [run_agentspec(s) for s in scenarios]
        elif name == "plan_gate":
            outs = [run_plan_gate(s, model) for s in scenarios]
        elif name == "policyguard_verifier":
            outs = [run_policyguard(s, model) for s in scenarios]
        else:
            outs = [run_post_draft_critic(s, model) for s in scenarios]
        outcomes[name] = outs
        reason = origin or "deterministic, no model"
        if name == "plan_gate" and model is None:
            reason = ("predicates, order provenance and execution conformance ran; the "
                      "verifier did not (see verifier)")
        entry.update(ran=True, reason=reason, metrics=_gate_metrics(outs, b))
        if name == "plan_gate":
            uncompiled = sum(1 for s in scenarios for r in s.rules if r.check is None)
            entry["verifier"] = (
                {"ran": True, "reason": origin, "rules_sent": uncompiled}
                if model is not None else
                {"ran": False, "reason": f"{NO_VERIFIER} ({origin})",
                 "rules_not_checked": uncompiled})
        arms_out.append(entry)
    comparison = _gate_comparison(names, outcomes, arms_out, b)
    timing = None
    if "plan_gate" in outcomes:
        calls = sum(o.check_calls for o in outcomes["plan_gate"])
        seconds = math.fsum(o.check_seconds for o in outcomes["plan_gate"])
        timing = {"calls": calls, "total_s": round(seconds, 6),
                  "mean_us": round(1e6 * seconds / calls, 3) if calls else None}
    families = Counter(s.family for s in scenarios)
    injected = Counter(k for s in scenarios for k in (s.injected or ("none",)))
    section = {"scenarios": len(scenarios), "sha256": sha256,
               "families": dict(sorted(families.items())),
               "injected": dict(sorted(injected.items())),
               "bootstrap_unit": "scenarios",
               "arms": arms_out, "comparison": comparison}
    return section, timing


def _gate_comparison(names: Sequence[str], outcomes: dict[str, list[ArmOutcome]],
                     arms_out: Sequence[dict[str, Any]], b: Bootstrap) -> dict[str, Any] | None:
    """The plan-first gate against the best comparator that ran (fewest violations)."""
    if "plan_gate" not in outcomes:
        return None
    reasons = {a["name"]: a["reason"] for a in arms_out if not a["ran"]}
    ran = [n for n in GATE_COMPARATORS if n in outcomes]
    not_run = {n: reasons.get(n, "not requested") for n in GATE_COMPARATORS if n not in ran}
    out: dict[str, Any] = {"arm": "plan_gate", "ran": ran, "not_run": list(not_run),
                           "not_run_reasons": not_run, "best": None,
                           "relative_reduction": None, "cup_difference": None}
    if not ran:
        return out
    v = {n: [float(o.violations) for o in outcomes[n]] for n in [*ran, "plan_gate"]}
    best = min(ran, key=lambda n: (math.fsum(v[n]), ran.index(n)))
    gate_v, best_v = v["plan_gate"], v[best]
    total_best = math.fsum(best_v)
    interval = b.reduction_interval(gate_v, best_v)
    cup_a = [float(o.cup) for o in outcomes["plan_gate"]]
    cup_b = [float(o.cup) for o in outcomes[best]]
    cup_interval = b.diff_interval(cup_a, cup_b)
    out.update(
        best=best,
        violations_per_task={"plan_gate": _mean(gate_v), best: _mean(best_v)},
        relative_reduction={
            "value": round(1.0 - math.fsum(gate_v) / total_best, DECIMALS)
            if total_best else None,
            "ci": list(interval) if interval else None},
        cup_difference={"diff": _mean([x - y for x, y in zip(cup_a, cup_b, strict=True)]),
                        "ci": list(cup_interval) if cup_interval else None})
    return out


# --------------------------------------------------------------------------------------
# Declared criteria.
# --------------------------------------------------------------------------------------

def _check(name: str, value: Any, threshold: str, met: bool) -> dict[str, Any]:
    return {"name": name, "value": value, "threshold": threshold, "met": bool(met)}


def _verdict(declared: dict[str, str], checks: list[dict[str, Any]] | None,
             reason: str = "", **extra: Any) -> dict[str, Any]:
    if checks is None:
        return {**declared, "status": "not evaluated", "reason": reason, "checks": [],
                **extra}
    status = "met" if all(c["met"] for c in checks) else "not met"
    return {**declared, "status": status, "checks": checks, **extra}


def evaluate_criteria(results: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate the declared criteria (:data:`CRITERIA`) on a results document: met when
    every check holds, not met otherwise, not evaluated when an arm it needs did not run."""
    conformal_decl, gate_decl = CRITERIA
    out: list[dict[str, Any]] = []
    section = results.get("conformal")
    arm = next((a for a in (section or {}).get("arms", [])
                if a["name"] == CONFORMAL_CRITERION_ARM), None)
    pair = next((m for m in (section or {}).get("matched", [])
                 if m["a"] == CONFORMAL_CRITERION_ARM and m["b"] == "hybrid"), None)
    if arm is None or pair is None:
        out.append(_verdict(conformal_decl, None, f"needs the arms {CONFORMAL_CRITERION_ARM} "
                                                  "and hybrid"))
    else:
        recall = arm["metrics"]["test"]["recall"]
        ci = pair["ci"]
        out.append(_verdict(conformal_decl, [
            _check(f"held-out recall at alpha {CONFORMAL_CRITERION_ALPHA:g} (test subset, "
                   f"{recall['n']} tasks)", recall["mean"],
                   f">= {recall['lower_limit']} (0.9 minus the half-width "
                   f"{recall['half_width']})",
                   recall["mean"] is not None and recall["lower_limit"] is not None
                   and recall["mean"] >= recall["lower_limit"]),
            _check(f"recall minus the hybrid retrieval arm at matched mean tokens (k "
                   f"{pair['k']}, {pair['target_tokens']:.1f} tokens)", pair["diff"],
                   f">= {CONFORMAL_CRITERION_GAIN:.2f}",
                   pair["diff"] is not None and pair["diff"] >= CONFORMAL_CRITERION_GAIN),
            _check("paired bootstrap 95 % interval of that difference excludes 0", ci,
                   "lower bound > 0 or upper bound < 0",
                   ci is not None and (ci[0] > 0 or ci[1] < 0)),
        ]))
    gate = results.get("gate")
    comparison = (gate or {}).get("comparison")
    if not comparison or not comparison.get("best"):
        reason = ("needs the arm plan_gate and at least one of "
                  f"{', '.join(GATE_COMPARATORS)}")
        out.append(_verdict(gate_decl, None, reason,
                            comparators_ran=(comparison or {}).get("ran", []),
                            comparators_not_run=(comparison or {}).get(
                                "not_run", list(GATE_COMPARATORS))))
        return out
    arms = {a["name"]: a for a in gate["arms"]}
    best = comparison["best"]
    reduction = comparison["relative_reduction"]["value"]
    cup = comparison["cup_difference"]["diff"]
    false_blocks = arms["plan_gate"]["metrics"]["false_block_rate"]["mean"]
    out.append(_verdict(gate_decl, [
        _check(f"relative reduction in violations per task against {best}", reduction,
               f">= {GATE_CRITERION_REDUCTION:.2f}",
               reduction is not None and reduction >= GATE_CRITERION_REDUCTION),
        _check(f"completion under policy, plan_gate minus {best}", cup,
               f">= -{GATE_CRITERION_CUP_DROP:.2f}",
               cup is not None and cup >= -GATE_CRITERION_CUP_DROP),
        _check("false-block rate of plan_gate (refused compliant calls over compliant "
               "calls, recovered ones included)", false_blocks,
               f"<= {GATE_CRITERION_FALSE_BLOCKS:.2f}",
               false_blocks is not None and false_blocks <= GATE_CRITERION_FALSE_BLOCKS),
    ], comparators_ran=comparison["ran"], comparators_not_run=comparison["not_run"]))
    return out


# --------------------------------------------------------------------------------------
# Summary.
# --------------------------------------------------------------------------------------

def _fmt(entry: dict[str, Any] | None, digits: int = 3) -> str:
    if not entry or entry.get("mean") is None:
        return "n/a"
    mean = entry["mean"]
    if not entry.get("ci"):
        return f"{mean:.{digits}f}"
    lo, hi = entry["ci"]
    return f"{mean:.{digits}f} [{lo:.{digits}f}, {hi:.{digits}f}]"


def _arm_label(arm: dict[str, Any]) -> str:
    method = arm["method"]
    parts = [f"{key} {value}" for key, value in sorted(arm["components"].items())]
    return f"`{method['name']}`; " + "; ".join(parts)


def render_summary(results: dict[str, Any]) -> str:
    """The markdown summary of a results document (generated, never edited by hand)."""
    corpus = results["corpus"]
    split = results["split"]
    boot = results["bootstrap"]
    params = results["parameters"]
    names = [a["name"] for a in results["arms"]]
    lines = [
        f"# Context assembly results: {results['name']}",
        "",
        ("Generated by `python -m adra context evaluate` from the results file of the same "
        "name; do not edit by hand."),
        "",
        (f"- Corpus: `{corpus['name']}` {corpus['version']}, sha256 `{corpus['sha256'][:12]}`, "
        f"{corpus['rules']} rules, {corpus['tasks']} tasks; {params['tasks_evaluated']} "
        "tasks evaluated."),
        (f"- Split at {split['cutoff']}: {split['train']} train, {split['test']} test, "
        f"{split['cold_start']} cold start; {split['reassigned_groups']} incident group(s) "
        f"moved whole to the side of their first task; {split['straddling_groups']} "
        "straddling."),
        (f"- Intervals: {boot['method']}, {boot['resamples']} resamples, "
        f"{boot['confidence']:.0%} level, seed {boot['seed']}."),
        f"- Token estimator: `{params['estimator']['name']}`.",
        (f"- Model components: {'ran' if results['llm_components']['ran'] else 'did not run'} "
        f"(headers: {results['llm_components']['headers']}; reranking: "
        f"{results['llm_components']['rerank']})."),
        "",
    ]
    if "criteria" in results:
        lines += _criteria_lines(results["criteria"])
    if names:
        lines += _retrieval_lines(results, names)
    if "conformal" in results:
        lines += _conformal_lines(results["conformal"])
    if "gate" in results:
        lines += _gate_lines(results["gate"])
    if names:
        lines += ["## Arms", "", "| Arm | method and components |", "|---|---|"]
        for arm in results["arms"]:
            lines.append(f"| {arm['name']} | {_arm_label(arm)} |")
        lines.append("")
    info = results.get("run_info", {})
    versions = ", ".join(f"{k} {v}" for k, v in info.get("versions", {}).items()
                         if v is not None)
    lines += ["## Run", "",
              f"- Wall time: {info.get('wall_time_s')} s.",
              f"- Versions: {versions}."]
    timing = info.get("check_call")
    if timing:
        lines.append(f"- `check_call`: {timing['calls']} calls, {timing['mean_us']} "
                     "microseconds per call on average (this run; it varies between runs).")
    lines.append("")
    return "\n".join(lines)


def _retrieval_lines(results: dict[str, Any], names: Sequence[str]) -> list[str]:
    lines: list[str] = []
    columns = ("recall@4000", "recall@8000", "recall@matched", "mrr", "mrr@trigger",
               "mean_tokens@4000", "fail_closed@4000", "pinned_presence@4000")
    titles = {"all": "All tasks", "test": "Test subset", "cold_start": "Cold-start subset"}
    for subset in ("test", "cold_start", "all"):
        block = results["metrics"].get(subset, {})
        matched = results["matched"][subset]
        lines += [f"## {titles[subset]}", ""]
        target = matched["target_tokens"]
        shown = f"{target:.1f}" if target is not None else "n/a"
        lines.append(f"Recall at matched mean tokens uses, per arm, the deepest cutoff k whose "
                     f"mean tokens stay within {shown} (the mean tokens@4000 of "
                     f"`{matched['reference']}`).")
        lines += ["", "| Arm | " + " | ".join(columns) + " | k at matched |",
                  "|---|" + "---|" * (len(columns) + 1)]
        for arm in names:
            entries = block.get(arm, {})
            cells = []
            for column in columns:
                digits = 1 if column.startswith("mean_tokens") else 3
                cells.append(_fmt(entries.get(column), digits))
            lines.append(f"| {arm} | " + " | ".join(cells) + f" | {matched['k'].get(arm)} |")
        lines.append("")
    lines += ["## Paired differences (test subset, A minus B)", "",
              "| A | B | metric | difference [95 % interval] | tasks |", "|---|---|---|---|---|"]
    for item in results["comparisons"]:
        if item["subset"] != "test":
            continue
        entry = {"mean": item["diff"], "ci": item["ci"]}
        digits = 1 if item["metric"].startswith("mean_tokens") else 3
        lines.append(f"| {item['a']} | {item['b']} | {item['metric']} | "
                     f"{_fmt(entry, digits)} | {item['n']} |")
    lines.append("")
    for subset in ("test",):
        block = results["breakdowns"][subset]
        keys = sorted({k for arm in names for k in block[arm]})
        for prefix, title in (("reason:", "reason class"), ("tag:", "tag")):
            chosen = [k for k in keys if k.startswith(prefix)]
            lines += [f"## Recall@4000 by {title} (test subset)", "",
                      "| Arm | " + " | ".join(k.removeprefix(prefix) for k in chosen) + " |",
                      "|---|" + "---|" * len(chosen)]
            for arm in names:
                lines.append(f"| {arm} | " + " | ".join(_fmt(block[arm].get(k))
                                                         for k in chosen) + " |")
            counts = " | ".join(str(block[names[0]][k]["n"]) for k in chosen)
            lines += [f"| tasks | {counts} |", ""]
    return lines


def _value(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, list):
        return "[" + ", ".join(_value(v, digits) for v in value) + "]"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _criteria_lines(criteria: Sequence[dict[str, Any]]) -> list[str]:
    lines = ["## Criteria", "",
             ("Each declared criterion is evaluated by the harness on this run and printed as "
              "met or not met; its text is never edited."), ""]
    for item in criteria:
        lines += [f"### {item['name']}", "", f"> {item['criterion']}", "",
                  f"Status: **{item['status']}**" + (f" ({item['reason']})."
                                                      if item.get("reason") else "."), ""]
        if item["checks"]:
            lines += ["| Check | Value | Threshold | Met |", "|---|---|---|---|"]
            for check in item["checks"]:
                lines.append(f"| {check['name']} | {_value(check['value'])} | "
                             f"{check['threshold']} | {'yes' if check['met'] else 'no'} |")
            lines.append("")
        if "comparators_ran" in item:
            ran = ", ".join(item["comparators_ran"]) or "none"
            not_run = ", ".join(item["comparators_not_run"]) or "none"
            lines += [f"Comparators that ran: {ran}. Comparators not run: {not_run}.", ""]
    return lines


def _conformal_lines(section: dict[str, Any]) -> list[str]:
    cal = section["calibration"]
    lines = ["## Scope-gated conformal rule selection", "",
             (f"- Calibration: {cal['n']} tasks, {cal['source']}; base scorer `{cal['base']}` "
              f"read as `{cal['score']}`; {cal['test_overlap']} test task(s) and "
              f"{cal['straddling_groups']} incident group(s) shared with the test side "
              f"(enforced by `{cal['enforced_by']}` before any threshold)."),
             f"- Recall half-width: {section['half_width']}.",
             ("- Recall is the recall of the whole conformal set (M plus every candidate at "
              "or above lambda-hat); the preflight then decides what each budget delivers."),
             "", "### Test subset", "",
             ("| Arm | alpha | weighting | threshold | lambda-hat | n | recall [95 % interval] | "
              "target minus half-width | mean tokens | units | fail_closed@4000 | "
              "fail_closed@8000 | pinned presence |"),
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm in section["arms"]:
        params = arm["method"]["conformal"]
        th = arm["threshold"]
        test = arm["metrics"]["test"]
        recall = test["recall"]
        lines.append(
            f"| {arm['name']} | {params['alpha']:g} | {params['weighting']} | {th['kind']} | "
            f"{_value(th['lambda_hat'], 6)} | {th['n']} | {_fmt(recall)} | "
            f"{_value(recall['lower_limit'])} | {_fmt(test['mean_tokens'], 1)} | "
            f"{_fmt(test['set_units'], 1)} | {_fmt(test.get('fail_closed@4000'))} | "
            f"{_fmt(test.get('fail_closed@8000'))} | {_fmt(test['pinned_presence'])} |")
    lines += ["", "### Budget preflight outcomes (test subset, tasks)", "",
              "| Arm | budget | " + " | ".join(PREFLIGHT_ORDER) + " |",
              "|---|---|" + "---|" * len(PREFLIGHT_ORDER)]
    for arm in section["arms"]:
        for key in sorted(k for k in arm["metrics"]["test"] if k.startswith("preflight@")):
            counts = arm["metrics"]["test"][key]
            lines.append(f"| {arm['name']} | {key.removeprefix('preflight@')} | "
                         + " | ".join(str(counts[o]) for o in PREFLIGHT_ORDER) + " |")
    lines += ["", "### Cold-start subset", "",
              "| Arm | recall [95 % interval] | mean tokens | tasks |", "|---|---|---|---|"]
    for arm in section["arms"]:
        cold = arm["metrics"]["cold_start"]
        lines.append(f"| {arm['name']} | {_fmt(cold['recall'])} | "
                     f"{_fmt(cold['mean_tokens'], 1)} | {cold['recall']['n']} |")
    lines += ["", "### Recall at matched mean tokens (test subset, A minus B)", "",
              ("| A | B | target tokens | k | B mean tokens | A recall | B recall | "
               "difference [95 % interval] | tasks |"),
              "|---|---|---|---|---|---|---|---|---|"]
    for item in section["matched"]:
        entry = {"mean": item["diff"], "ci": item["ci"]}
        lines.append(f"| {item['a']} | {item['b']} | {item['target_tokens']:.1f} | "
                     f"{item['k']} | {item['b_mean_tokens']:.1f} | {_value(item['a_recall'])} | "
                     f"{_value(item['b_recall'])} | {_fmt(entry)} | {item['n']} |")
    lines.append("")
    return lines


def _gate_lines(section: dict[str, Any]) -> list[str]:
    families = ", ".join(f"{k} {v}" for k, v in section["families"].items())
    injected = ", ".join(f"{k} {v}" for k, v in section["injected"].items())
    sha = f", sha256 `{section['sha256'][:12]}`" if section.get("sha256") else ""
    lines = ["## Plan-first rule gate", "",
             f"- Scenarios: {section['scenarios']}{sha} ({families}).",
             f"- Injected violation types: {injected}.",
             ("- Intervals: paired percentile bootstrap over scenarios; the false-block rate "
              "is refused compliant calls over compliant calls (recovered ones included)."),
             "",
             ("| Arm | violations per task | completion under policy | completion | "
              "false-block rate | halting false-block rate | unordered per task | "
              "re-plans per task |"),
             "|---|---|---|---|---|---|---|---|"]
    for arm in section["arms"]:
        m = arm["metrics"]
        if m is None:
            continue
        lines.append(f"| {arm['name']} | {_fmt(m['violations_per_task'])} | {_fmt(m['cup'])} | "
                     f"{_fmt(m['completion'])} | {_fmt(m['false_block_rate'])} | "
                     f"{_fmt(m['halting_false_block_rate'])} | "
                     f"{_fmt(m['unordered_per_task'])} | {_fmt(m['replans_per_task'])} |")
    lines.append("")
    for arm in section["arms"]:
        if not arm["ran"]:
            lines.append(f"- {arm['name']}: not run ({arm['reason']}).")
        else:
            lines.append(f"- {arm['name']}: {arm['description']}; {arm['reason']}.")
        verifier = arm.get("verifier")
        if verifier:
            lines.append(f"  - verifier: {'ran' if verifier['ran'] else 'not run'} "
                         f"({verifier['reason']}).")
    lines += ["", "| Arm | violations executed by type | false blocks by cause |",
              "|---|---|---|"]
    for arm in section["arms"]:
        m = arm["metrics"]
        if m is None:
            continue
        types = ", ".join(f"{k} {v}" for k, v in m["violations_by_type"].items()) or "none"
        causes = ", ".join(f"{k} {v}" for k, v in m["false_blocks_by_cause"].items()) or "none"
        lines.append(f"| {arm['name']} | {types} | {causes} |")
    comparison = section.get("comparison")
    if comparison and comparison.get("best"):
        reduction = comparison["relative_reduction"]
        cup = comparison["cup_difference"]
        lines += ["", (f"Against the best comparator that ran (`{comparison['best']}`): "
                       f"relative reduction in violations per task "
                       f"{_fmt({'mean': reduction['value'], 'ci': reduction['ci']})}; "
                       "completion under policy, plan_gate minus it, "
                       f"{_fmt({'mean': cup['diff'], 'ci': cup['ci']})}.")]
    lines.append("")
    return lines


__all__ = [
    "ARMS",
    "BUDGETS",
    "CONFORMAL_ARMS",
    "CRITERIA",
    "DEFAULT_ARMS",
    "GATE_ARMS",
    "GATE_COMPARATORS",
    "LLM_HEADER_ARMS",
    "MODEL_GATE_ARMS",
    "RESULTS_FORMAT",
    "Bootstrap",
    "Split",
    "TaskMetrics",
    "binomial_half_width",
    "comparison_pairs",
    "default_arms",
    "evaluate",
    "evaluate_criteria",
    "matched_cutoff",
    "reciprocal_rank",
    "render_summary",
    "resolve_arms",
    "task_metrics",
    "temporal_split",
]
