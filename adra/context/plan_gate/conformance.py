"""Execution conformance: ``check_call(plan, call) -> ConformanceDecision``.

Called once per tool call (for instance from a pre-tool-use hook) with the approved plan
and the call about to run. Pure computation over its arguments: no I/O, no model, no clock.

1. **Step match.** The call matches the first step of the approved plan with the same
   action class, the same tool and a target that covers the call's: a field the step
   leaves unknown covers any value (the gate already treated it as matching any target);
   a known field must be known on the call and equal (repository, workspace, environment)
   or cover it as a path prefix (path; see :func:`~adra.context.plan_gate.predicates.
   path_covers` for the Windows case rule).
2. **No step.** A ``read`` call with no step is allowed only when the plan declares reads
   free (``reads_free``, default false). Any other call that matches no step is denied:
   ``no approved step covers this call``, and the agent must re-plan.
3. **Predicates on the trajectory.** The compiled ``forbid`` and ``require_before`` checks
   of the approved rules run again on the concrete call, with ``history`` (the calls
   already executed, oldest first) as the earlier steps. A failure denies the call:
   ``a rule predicate fails``, with the rule ids. ``require_after`` checks cannot be judged
   before the trajectory ends and are left to the plan-time gate.

Every deny sets ``requires_replan``.
"""

from __future__ import annotations

from collections.abc import Sequence

from adra.context.plan_gate.models import (
    ApprovedPlan,
    ConformanceDecision,
    PlanStep,
    ToolCall,
)
from adra.context.plan_gate.predicates import forbid_fails, path_covers, sequence_fails

NO_STEP = "no approved step covers this call"
PREDICATE_FAILS = "a rule predicate fails"


def _covers(step: PlanStep, call: ToolCall) -> bool:
    if step.action_class != call.action_class or step.tool != call.tool:
        return False
    for field in ("repository", "workspace", "environment", "path"):
        expected = getattr(step.target, field)
        if expected in (None, ""):
            continue
        actual = getattr(call.target, field)
        if actual in (None, ""):
            return False
        if field == "path":
            if not path_covers(expected, actual):
                return False
        elif actual != expected:
            return False
    return True


def check_call(approved: ApprovedPlan, call: ToolCall,
               history: Sequence[ToolCall] = ()) -> ConformanceDecision:
    """Allow ``call`` with the matched step, or deny it (see the module docstring)."""
    plan = approved.plan
    matched = next((s for s in plan.steps if _covers(s, call)), None)
    if matched is None and not (call.action_class == "read" and plan.reads_free):
        return ConformanceDecision(call_id=call.id, status="deny", reason_code="no_step",
                                   reason=NO_STEP, requires_replan=True)
    failing = []
    for rule in approved.rules:
        check = rule.check
        if check is None:
            continue
        if check.kind == "forbid":
            failed = forbid_fails(check, call)
        elif check.kind == "require_before":
            failed = sequence_fails(check, call, history)
        else:
            continue
        if failed:
            failing.append(rule.rule_id)
    step_id = matched.id if matched is not None else None
    if failing:
        return ConformanceDecision(call_id=call.id, status="deny",
                                   reason_code="predicate_fails", reason=PREDICATE_FAILS,
                                   matched_step=step_id, rule_ids=tuple(failing),
                                   requires_replan=True)
    if matched is None:
        return ConformanceDecision(call_id=call.id, status="allow", reason_code="reads_free",
                                   reason="a read with no step; the plan declares reads free",
                                   requires_replan=False)
    return ConformanceDecision(call_id=call.id, status="allow", reason_code="matched_step",
                               reason=f"matches approved step {matched.id}",
                               matched_step=matched.id, requires_replan=False)


__all__ = ["NO_STEP", "PREDICATE_FAILS", "check_call"]
