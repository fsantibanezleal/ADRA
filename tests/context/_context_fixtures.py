"""Small hand-built rule sets for the context-assembly tests."""

from __future__ import annotations

from datetime import UTC, datetime

T0 = datetime(2025, 1, 1, tzinfo=UTC)


def rule(rule_id: str, body: str, *, title: str | None = None, kind: str = "memory_fact",
         pinned: bool = False, created: datetime = T0, **scope):
    """A ``RuleUnit`` with the given scope dimensions (each a tuple; empty means any)."""
    from adra.context import RuleScope, RuleUnit

    return RuleUnit(
        id=rule_id, source_kind=kind, path=f"rules/{rule_id}.md",
        title=title or rule_id.replace("-", " "), body=body,
        heading_trail=("Rules", title or rule_id), scope=RuleScope(**scope), pinned=pinned,
        created=created, modified=created)


def query(task: str = "", budget: int = 4000, **fields):
    from adra.context import ContextQuery

    return ContextQuery(task=task, budget_tokens=budget, **fields)


def small_rules():
    """Six rules: two pinned (one global, one scoped to prod deploys), scoped and free ones."""
    return [
        rule("secret-never-committed", "Never commit a credential or token to any repository.",
             pinned=True),
        rule("prod-deploy-via-pipeline",
             "Production deploys run only through the release pipeline, never by hand.",
             pinned=True, environments=("prod",), action_classes=("deploy",)),
        rule("ingest-tests-layout", "In the ingest repositories tests live under tests/unit.",
             repositories=("ingest-*",), task_types=("code_review",)),
        rule("backfill-unpause-after",
             "After a backfill completes, unpause the live job and compare row counts.",
             kind="rules_file"),
        rule("warehouse-grain-test", "Every warehouse model declares a grain test.",
             repositories=("warehouse-models",)),
        rule("timezone-utc", "Report timestamps in UTC and state the offset.", kind="convention"),
    ]
