"""The budget preflight of a conformal selection (ADR-0014).

The conformal set is never truncated to fit a budget: a truncated set would lose the
coverage the threshold was calibrated for, silently. Before anything is delivered the
preflight compares the tokens of M plus the conformal set with the budget and takes the
first outcome of :data:`PREFLIGHT_ORDER` that applies:

1. ``fits``: the whole set fits; it is delivered in full text.
2. ``split_required``: the set does not fit, but splitting the task along a scope
   dimension would give parts that each fit. The dimensions are named, with the tokens of
   every part, and M alone is delivered (fail closed). A dimension is offered when the
   query takes several action classes (one part per class), or when the query leaves a
   single-valued dimension (workspace, repository, task type, environment) unknown and the
   units at stake name values for it (one part per named value, plus ``*`` for any other
   value). A part keeps the units whose scope does not fail on it; its M is the pinned
   units that hold on it (stating a value can add a pinned unit). Action classes left
   unknown are split over the six classes.
3. ``compressed``: no split fits, but statement lines do. First the candidates only are
   compressed (M stays in full text); when that is still over budget, every unit is. The
   statement line of a unit is its rule id, a colon and a space, then its title
   (:data:`adra.context.models.STATEMENT_LINE`); the full text is looked up by rule id
   when needed.
4. ``escalate``: nothing fits; M alone is delivered in full text and the task goes to its
   owner with the numbers.

A pinned unit is never dropped: M is delivered in every outcome, in full text except in
the last stage of ``compressed``. Every number of every option is recorded on the
:class:`~adra.context.models.PreflightRecord`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from adra.context.models import (
    ACTION_CLASSES,
    SCOPE_DIMENSIONS,
    CompressedUnit,
    ContextQuery,
    PreflightRecord,
    RuleUnit,
    SplitOption,
    statement_line,
)
from adra.context.scope import decide, match
from adra.context.tokens import TokenEstimator, render_unit

PREFLIGHT_ORDER: tuple[str, ...] = ("fits", "split_required", "compressed", "escalate")
ANY_OTHER = "*"
_FIELD = {"workspaces": "workspace", "repositories": "repository", "task_types": "task_type",
          "environments": "environment"}
_GLOB = set("*?[")


@dataclass(frozen=True)
class DeliveredUnit:
    rule_id: str
    tokens: int
    compressed: bool
    mandatory: bool


@dataclass(frozen=True)
class PreflightResult:
    record: PreflightRecord
    delivered: tuple[DeliveredUnit, ...]
    compressed: tuple[CompressedUnit, ...]


def _parts(query: ContextQuery, dimension: str, at_stake: Sequence[RuleUnit]
           ) -> list[tuple[str, ContextQuery]]:
    if dimension == "action_classes":
        if len(query.action_classes) > 1:
            values = sorted(query.action_classes)
        elif not query.action_classes:
            values = list(ACTION_CLASSES)
        else:
            return []
        return [(v, query.model_copy(update={"action_classes": (v,)})) for v in values]
    field = _FIELD[dimension]
    if getattr(query, field) not in (None, ""):
        return []
    named: set[str] = set()
    for rule in at_stake:
        for value in getattr(rule.scope, dimension):
            if dimension == "repositories" and _GLOB & set(value):
                continue
            named.add(value)
    if not named:
        return []
    values = [*sorted(named), ANY_OTHER]
    return [(v, query.model_copy(update={field: v})) for v in values]


def preflight(query: ContextQuery, rules: Sequence[RuleUnit], mandatory_ids: Sequence[str],
              member_ids: Sequence[str], estimator: TokenEstimator, *,
              budget: int | None = None) -> PreflightResult:
    """Check M plus the conformal set against the budget (see the module docstring)."""
    budget = query.budget_tokens if budget is None else budget
    index = {r.id: r for r in rules}
    mandatory = list(dict.fromkeys(mandatory_ids))
    members = [m for m in dict.fromkeys(member_ids) if m not in set(mandatory)]
    cache: dict[tuple[str, bool], int] = {}

    def full(rule_id: str) -> int:
        key = (rule_id, False)
        if key not in cache:
            cache[key] = estimator.count(render_unit(index[rule_id]))
        return cache[key]

    def line(rule_id: str) -> int:
        key = (rule_id, True)
        if key not in cache:
            cache[key] = estimator.count(statement_line(index[rule_id]))
        return cache[key]

    m_tokens = sum(full(r) for r in mandatory)
    set_tokens = m_tokens + sum(full(r) for r in members)

    def deliver(full_ids: Sequence[str], compressed_ids: Sequence[str]) -> tuple[
            tuple[DeliveredUnit, ...], tuple[CompressedUnit, ...]]:
        squeezed = set(compressed_ids)
        delivered = []
        compressed = []
        for rule_id in [*mandatory, *members]:
            if rule_id in squeezed:
                text = statement_line(index[rule_id])
                tokens = line(rule_id)
                compressed.append(CompressedUnit(rule_id=rule_id, text=text, tokens=tokens,
                                                 mandatory=rule_id in mandatory))
                delivered.append(DeliveredUnit(rule_id, tokens, True, rule_id in mandatory))
            elif rule_id in full_ids:
                delivered.append(DeliveredUnit(rule_id, full(rule_id), False,
                                               rule_id in mandatory))
        return tuple(delivered), tuple(compressed)

    base = {"budget_tokens": budget, "set_units": len(mandatory) + len(members),
            "set_tokens": set_tokens, "mandatory_tokens": m_tokens}
    if set_tokens <= budget:
        delivered, compressed = deliver([*mandatory, *members], ())
        record = PreflightRecord(outcome="fits", reason=(
            f"M and the conformal set ({base['set_units']} units, {set_tokens} tokens) fit "
            f"the budget of {budget}"), **base)
        return PreflightResult(record, delivered, compressed)

    # Split options.
    decision = decide(query, rules)
    unknown_pinned = [r for r in decision.unknown if r.pinned]
    at_stake = [index[r] for r in [*mandatory, *members]] + unknown_pinned
    options: list[SplitOption] = []
    for dimension in SCOPE_DIMENSIONS:
        parts = _parts(query, dimension, at_stake)
        if len(parts) < 2:
            continue
        values, part_tokens = [], []
        for value, narrowed in parts:
            m_part = [r.id for r in (*(index[m] for m in mandatory), *unknown_pinned)
                      if r.pinned and match(r, narrowed).status == "holds"]
            rest = [m for m in members if match(index[m], narrowed).status != "fails"]
            ids = list(dict.fromkeys([*m_part, *rest]))
            values.append(value)
            part_tokens.append(sum(full(r) for r in ids))
        options.append(SplitOption(dimension=dimension, values=tuple(values),
                                   tokens=tuple(part_tokens),
                                   fits=all(t <= budget for t in part_tokens)))
    fitting = tuple(o.dimension for o in options if o.fits)
    cand_tokens = m_tokens + sum(line(r) for r in members)
    all_tokens = sum(line(r) for r in [*mandatory, *members])
    numbers = dict(base, split=tuple(options), split_dimensions=fitting,
                   compressed_candidates_tokens=cand_tokens, compressed_all_tokens=all_tokens)
    over = (f"M and the conformal set ({base['set_units']} units, {set_tokens} tokens) exceed "
            f"the budget of {budget} by {set_tokens - budget}; nothing is truncated")
    if fitting:
        delivered, compressed = deliver(mandatory, ())
        record = PreflightRecord(outcome="split_required", reason=(
            f"{over}; split the task along {', '.join(fitting)}: every part fits; M alone "
            "is delivered"), **numbers)
        return PreflightResult(record, delivered, compressed)
    if cand_tokens <= budget:
        delivered, compressed = deliver(mandatory, members)
        record = PreflightRecord(outcome="compressed", compressed_scope="candidates", reason=(
            f"{over}; no split fits; M in full text and {len(members)} candidates as "
            f"statement lines take {cand_tokens} tokens"), **numbers)
        return PreflightResult(record, delivered, compressed)
    if all_tokens <= budget:
        delivered, compressed = deliver((), [*mandatory, *members])
        record = PreflightRecord(outcome="compressed", compressed_scope="all", reason=(
            f"{over}; no split fits; every unit as a statement line takes {all_tokens} "
            "tokens"), **numbers)
        return PreflightResult(record, delivered, compressed)
    delivered, compressed = deliver(mandatory, ())
    record = PreflightRecord(outcome="escalate", reason=(
        f"{over}; no split fits and statement lines need {all_tokens} tokens; M alone is "
        "delivered and the task escalates to its owner"), **numbers)
    return PreflightResult(record, delivered, compressed)


__all__ = ["ANY_OTHER", "PREFLIGHT_ORDER", "DeliveredUnit", "PreflightResult", "preflight"]
