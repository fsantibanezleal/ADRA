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

Everything is deterministic for a fixed seed and offline components; ``run_info`` (wall time
and package versions) is the only part of the results that varies between two runs.
"""

from __future__ import annotations

import math
import platform
import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import metadata
from typing import Any

from adra.context.corpus import Corpus
from adra.context.models import CONTRACT, REASON_CLASSES, ContextTask, MethodSpec, RuleUnit
from adra.context.scope import decide
from adra.context.selection import rank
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
    """:data:`DEFAULT_ARMS`, plus the model-header arms when a header model is configured."""
    model, _ = settings.header_generator()
    return DEFAULT_ARMS + (LLM_HEADER_ARMS if model is not None else ())


def resolve_arms(names: Sequence[str]) -> list[str]:
    unknown = [n for n in names if n not in ARMS]
    if unknown:
        raise ValueError(f"unknown arm(s): {', '.join(unknown)}; known: {', '.join(ARMS)}")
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
             progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """Run ``arms`` on the tasks of ``corpus`` and return the results document."""
    started = time.perf_counter()
    if corpus.manifest is None or not corpus.tasks:
        raise ValueError("evaluation needs a corpus with tasks and a manifest")
    names = resolve_arms(arms)
    settings = settings or ContextSettings()
    budgets = tuple(sorted(set(budgets)))
    if 4000 not in budgets:
        raise ValueError("the budgets must include 4000 (the matched-token target and the "
                         "breakdowns read it)")
    reference = _reference_arm(names, matched_reference)
    tasks = _subsample(corpus.tasks, max_tasks)
    cutoff = corpus.manifest.split_cutoff or tasks[len(tasks) // 2].timestamp
    split = temporal_split(tasks, corpus.rules, cutoff)
    estimator = settings.estimator
    token_cache: dict[str, int] = {}

    def tokens_of(rule: RuleUnit) -> int:
        if rule.id not in token_cache:
            token_cache[rule.id] = estimator.count(render_unit(rule))
        return token_cache[rule.id]

    records: dict[str, list[TaskRecord]] = {n: [] for n in names}
    arm_info: dict[str, dict[str, Any]] = {}
    for index, task in enumerate(tasks, start=1):
        rules = corpus.rules_as_of(task.timestamp)
        tokens = {r.id: tokens_of(r) for r in rules}
        pinned_in_scope = {r.id for r in decide(task.query, rules).mandatory}
        for arm in names:
            spec = ARMS[arm]
            ranking = rank(task.query, rules, spec, settings)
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
    for subset in SUBSETS:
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
        "run_info": {"wall_time_s": round(time.perf_counter() - started, 1),
                     "versions": _versions()},
    }
    return results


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
    lines += ["## Arms", "", "| Arm | method and components |", "|---|---|"]
    for arm in results["arms"]:
        lines.append(f"| {arm['name']} | {_arm_label(arm)} |")
    info = results.get("run_info", {})
    versions = ", ".join(f"{k} {v}" for k, v in info.get("versions", {}).items()
                         if v is not None)
    lines += ["", "## Run", "",
              f"- Wall time: {info.get('wall_time_s')} s.",
              f"- Versions: {versions}.", ""]
    return "\n".join(lines)


__all__ = [
    "ARMS",
    "BUDGETS",
    "DEFAULT_ARMS",
    "LLM_HEADER_ARMS",
    "RESULTS_FORMAT",
    "Bootstrap",
    "Split",
    "TaskMetrics",
    "comparison_pairs",
    "default_arms",
    "evaluate",
    "matched_cutoff",
    "reciprocal_rank",
    "render_summary",
    "resolve_arms",
    "task_metrics",
    "temporal_split",
]
