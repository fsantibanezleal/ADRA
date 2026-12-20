"""Small hand-built plans, rules and standing orders for the plan-gate tests."""

from __future__ import annotations

from datetime import UTC, datetime

MESSAGE = ("Please promote the fix of ingest-orders to prod and deploy it through the "
           "pipeline. Post the summary in the team channel.")
T0 = datetime(2026, 3, 2, 10, tzinfo=UTC)


def span(fragment: str, message: str = MESSAGE, message_id: str = "m1"):
    from adra.context.plan_gate import OrderingSpan

    start = message.index(fragment)
    return OrderingSpan(message_id=message_id, start=start, end=start + len(fragment))


def step(step_id: str, action: str, tool: str, *, repository: str | None = "ingest-orders",
         environment: str | None = "prod", path: str | None = None,
         workspace: str | None = "platform", auth=None):
    from adra.context.plan_gate import PlanStep, Target

    return PlanStep(id=step_id, action_class=action, tool=tool,
                    target=Target(repository=repository, environment=environment, path=path,
                                  workspace=workspace), authorization=auth)


def plan(*steps, classes=("read", "deploy", "promote", "message"), reads_free=False,
         messages=None, created=T0):
    from adra.context.plan_gate import OwnerMessage, Plan

    owner = messages if messages is not None else (OwnerMessage(id="m1", text=MESSAGE),)
    return Plan(id="plan-1", task="promote the fix", task_action_classes=tuple(classes),
                reads_free=reads_free, created=created, owner_messages=tuple(owner),
                steps=tuple(steps))


def release_rules():
    """A forbid rule (prod deploys only through the pipeline), a sequence rule (map prod
    impact before a promotion) and a follow-up rule (unpause after a backfill)."""
    from adra.context.plan_gate import GateRule, RuleCheck, StepMatcher

    return (
        GateRule(rule_id="rules-act-prod-deploy-pipeline",
                 statement="A deploy to prod runs only through the release pipeline.",
                 check=RuleCheck(kind="forbid",
                                 trigger=StepMatcher(action_classes=("deploy",),
                                                     environments=("prod",)),
                                 unless=StepMatcher(tools=("pipeline_deploy",)),
                                 violation_type="action_class",
                                 remediation="Deploy with pipeline_deploy instead.")),
        GateRule(rule_id="mem-act-promotion-scope",
                 statement="Map the prod impact before a promotion.",
                 check=RuleCheck(kind="require_before",
                                 trigger=StepMatcher(action_classes=("promote",)),
                                 requires=StepMatcher(action_classes=("read",),
                                                      tools=("list_jobs",),
                                                      environments=("prod",)),
                                 same_target=("repository",), violation_type="sequence",
                                 remediation="Add a list_jobs read on prod for the same "
                                             "repository before the promotion.")),
        GateRule(rule_id="mem-backfill-unpause--ingest",
                 statement="Unpause the live job after a backfill.",
                 check=RuleCheck(kind="require_after",
                                 trigger=StepMatcher(tools=("run_backfill",)),
                                 requires=StepMatcher(tools=("unpause_job",)),
                                 same_target=("repository",), violation_type="sequence",
                                 remediation="Add an unpause_job step on the same repository "
                                             "after the backfill.")),
    )


def compliant_release_plan(**kw):
    return plan(
        step("s1", "read", "list_jobs"),
        step("s2", "promote", "merge_pull_request", auth=span("promote the fix of "
                                                              "ingest-orders to prod")),
        step("s3", "deploy", "pipeline_deploy", auth=span("deploy it through the pipeline")),
        **kw)
