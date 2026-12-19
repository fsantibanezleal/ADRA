"""The scope decision table with pinned rules.

Every rule unit is one row of a decision table whose input columns are the five scope
dimensions (workspace, repository glob, task type, environment, action classes). An empty
entry is "any" (``-`` in decision-table notation). The hit policy is **collect**: every row
whose entries hold is returned, none is chosen over another.

An entry is evaluated against the query with three outcomes:

- *holds*: the dimension is empty on the rule, or the query states a value that matches
  (an exact value; for repositories a glob matched with :func:`fnmatch.fnmatchcase`; for
  action classes a non-empty intersection with the actions the task may take);
- *fails*: the rule restricts the dimension and the query states a value that does not
  match;
- *unknown*: the rule restricts the dimension and the query leaves it empty.

A row holds when every entry holds, fails when any entry fails, and is unknown otherwise.
The table is complete: every query, with or without scope fields, gets an answer, and every
row lands in exactly one of the three outcomes. The mandatory set M is the pinned rows that
hold; unknown is never enough for M, so a query with no scope fields gets only the unscoped
pinned rules. M is ordered by specificity (the number of restricted dimensions, most first)
and then by rule id.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Literal

from adra.context.models import ContextQuery, RuleUnit

Outcome = Literal["holds", "fails", "unknown"]

# The query field each scope dimension reads.
_QUERY_FIELD = {"workspaces": "workspace", "repositories": "repository",
                "task_types": "task_type", "environments": "environment",
                "action_classes": "action_classes"}


@dataclass(frozen=True)
class ScopeMatch:
    """The outcome of one row: its status and which dimensions matched, failed or were
    unknown (each in declaration order)."""

    status: Outcome
    matched: tuple[str, ...]
    failed: tuple[str, ...]
    unknown: tuple[str, ...]

    @property
    def specificity(self) -> int:
        return len(self.matched) + len(self.failed) + len(self.unknown)


@dataclass(frozen=True)
class ScopeDecision:
    """The collected outcome of the whole table for one query."""

    mandatory: tuple[RuleUnit, ...]
    holds: tuple[RuleUnit, ...]
    unknown: tuple[RuleUnit, ...]
    fails: tuple[RuleUnit, ...]
    matches: dict[str, ScopeMatch]

    def reason(self, rule_id: str) -> str:
        m = self.matches[rule_id]
        if not m.matched:
            return "scope holds: unscoped"
        return "scope holds: " + ", ".join(m.matched)


def _entry(dimension: str, allowed: tuple[str, ...], query: ContextQuery) -> Outcome:
    if not allowed:
        return "holds"
    value = getattr(query, _QUERY_FIELD[dimension])
    if dimension == "action_classes":
        if not value:
            return "unknown"
        return "holds" if set(value) & set(allowed) else "fails"
    if value is None or value == "":
        return "unknown"
    if dimension == "repositories":
        return "holds" if any(fnmatchcase(value, pattern) for pattern in allowed) else "fails"
    return "holds" if value in allowed else "fails"


def match(rule: RuleUnit, query: ContextQuery) -> ScopeMatch:
    """Evaluate one row (rule) of the table against ``query``."""
    matched: list[str] = []
    failed: list[str] = []
    unknown: list[str] = []
    for dimension in rule.scope.specified():
        outcome = _entry(dimension, getattr(rule.scope, dimension), query)
        {"holds": matched, "fails": failed, "unknown": unknown}[outcome].append(dimension)
    status: Outcome = "fails" if failed else ("unknown" if unknown else "holds")
    return ScopeMatch(status, tuple(matched), tuple(failed), tuple(unknown))


def _order(rules: list[RuleUnit], matches: dict[str, ScopeMatch]) -> tuple[RuleUnit, ...]:
    return tuple(sorted(rules, key=lambda r: (-matches[r.id].specificity, r.id)))


def decide(query: ContextQuery, rules: Sequence[RuleUnit]) -> ScopeDecision:
    """Collect every row's outcome; M is the pinned rows that hold."""
    matches = {r.id: match(r, query) for r in rules}
    holds = [r for r in rules if matches[r.id].status == "holds"]
    unknown = [r for r in rules if matches[r.id].status == "unknown"]
    fails = [r for r in rules if matches[r.id].status == "fails"]
    mandatory = [r for r in holds if r.pinned]
    return ScopeDecision(mandatory=_order(mandatory, matches), holds=_order(holds, matches),
                         unknown=_order(unknown, matches), fails=_order(fails, matches),
                         matches=matches)


def scope_table_ranking(decision: ScopeDecision) -> tuple[RuleUnit, ...]:
    """The scope table alone: after M, the non-pinned rows that hold with at least one
    restricted dimension (rows scoped to this query), by specificity and then id. An
    unscoped non-pinned row says nothing about the query and is not collected here."""
    return tuple(r for r in decision.holds if not r.pinned and decision.matches[r.id].matched)


__all__ = ["ScopeDecision", "ScopeMatch", "decide", "match", "scope_table_ranking"]
