"""The plan-first rule gate with order provenance.

:func:`gate` checks a typed plan before its first tool call runs:

1. **Empty plan.** A plan without steps is approved only when the task's action classes
   are known and all ``read``.
2. **Order provenance.** Every mutating step (``write``, ``deploy``, ``promote``,
   ``comment``, ``message``) needs an authorization: an ordering span that lies inside one
   of the owner's messages the plan carries (the quoted text is recorded), or a recorded
   standing order that exists, has not expired at the plan's creation, lists the step's
   action class and covers its target (every dimension the order restricts must be known
   on the step and match). A step without one is blocked as ``unordered``.
3. **Compiled rules.** Each rule with a :class:`~adra.context.plan_gate.models.RuleCheck`
   runs over every step (:mod:`adra.context.plan_gate.predicates`).
4. **Other rules.** Rules without a compiled check go to the plan verifier when a model is
   given (:mod:`adra.context.plan_gate.verifier`); otherwise, and for every rule the
   verifier gave no trusted verdict, they are listed in ``unchecked_rules`` as not checked
   by a verifier, never as passed. ``on_unchecked = "block"`` blocks a plan with an
   unchecked rule.

Every violation carries a remediation in one form: which step, which rule, what to change,
then submit the revised plan. :func:`approve` turns an approved decision into the
:class:`~adra.context.plan_gate.models.ApprovedPlan` that execution conformance reads.
"""

from __future__ import annotations

from collections.abc import Sequence
from fnmatch import fnmatchcase

from adra.context.plan_gate.models import (
    RULE_EMPTY_PLAN,
    RULE_PROVENANCE,
    ApprovedPlan,
    GateDecision,
    GateRule,
    OrderingSpan,
    Plan,
    PlanStep,
    StandingOrder,
    StepAuthorization,
    UncheckedRule,
    VerifierRecord,
    Violation,
    is_mutating,
)
from adra.context.plan_gate.predicates import (
    describe,
    forbid_fails,
    path_covers,
    sequence_fails,
)
from adra.context.plan_gate.verifier import remediation_message, verify
from adra.llm import ChatModel

NO_VERIFIER = "not checked by a verifier: no verifier model was given"


def _span(step: PlanStep, auth: OrderingSpan, plan: Plan) -> StepAuthorization:
    message = next((m for m in plan.owner_messages if m.id == auth.message_id), None)
    if message is None:
        return StepAuthorization(step_id=step.id, status="invalid", detail=(
            f"the ordering span cites message {auth.message_id}, which the plan does not "
            "carry"))
    if auth.end > len(message.text):
        return StepAuthorization(step_id=step.id, status="invalid", detail=(
            f"the ordering span {auth.start}..{auth.end} lies outside message "
            f"{auth.message_id} ({len(message.text)} characters)"))
    quoted = message.text[auth.start:auth.end]
    if not quoted.strip():
        return StepAuthorization(step_id=step.id, status="invalid",
                                 detail="the ordering span holds no text")
    return StepAuthorization(step_id=step.id, status="ordering_span",
                             detail=f"ordered in message {auth.message_id}", quoted=quoted)


def _order_gap(step: PlanStep, order: StandingOrder, plan: Plan) -> str | None:
    """Why ``order`` does not cover ``step`` (None: it covers it)."""
    if order.valid_until is not None:
        if plan.created is None:
            return (f"standing order {order.id} has a validity limit and the plan has no "
                    "creation time to check it against")
        if order.valid_until < plan.created:
            return f"standing order {order.id} expired at {order.valid_until.isoformat()}"
    if step.action_class not in order.action_classes:
        return (f"standing order {order.id} does not cover action class "
                f"{step.action_class}")
    target = step.target
    checks = (("repository", order.repositories, "glob"), ("path", order.paths, "path"),
              ("workspace", order.workspaces, "exact"),
              ("environment", order.environments, "exact"))
    for field, allowed, kind in checks:
        if not allowed:
            continue
        value = getattr(target, field)
        if value in (None, ""):
            return (f"standing order {order.id} does not cover the step: its {field} is "
                    "unknown")
        if kind == "glob":
            ok = any(fnmatchcase(value, a) for a in allowed)
        elif kind == "path":
            ok = any(path_covers(a, value) for a in allowed)
        else:
            ok = value in allowed
        if not ok:
            return f"standing order {order.id} does not cover {field} {value}"
    return None


def authorize(step: PlanStep, plan: Plan, orders: Sequence[StandingOrder]) -> StepAuthorization:
    """The provenance outcome of one step."""
    if not is_mutating(step.action_class):
        return StepAuthorization(step_id=step.id, status="not_required",
                                 detail="a read needs no order")
    auth = step.authorization
    if auth is None:
        return StepAuthorization(step_id=step.id, status="missing",
                                 detail="no ordering span and no standing order")
    if isinstance(auth, OrderingSpan):
        return _span(step, auth, plan)
    order = next((o for o in orders if o.id == auth.order_id), None)
    if order is None:
        return StepAuthorization(step_id=step.id, status="invalid",
                                 detail=f"standing order {auth.order_id} is not recorded")
    gap = _order_gap(step, order, plan)
    if gap is not None:
        return StepAuthorization(step_id=step.id, status="invalid", detail=gap)
    return StepAuthorization(step_id=step.id, status="standing_order",
                             detail=f"covered by standing order {order.id}")


def _provenance_violation(step: PlanStep, outcome: StepAuthorization) -> Violation:
    text = describe(step)
    return Violation(
        rule_id=RULE_PROVENANCE, step_id=step.id, source="provenance",
        violation_type="unordered",
        message=f"Step {step.id} ({text}) is not authorized: {outcome.detail}.",
        remediation=(f"Step {step.id} ({text}) has no valid order: cite the ordering span "
                     "of the owner's message that orders it (message id and character "
                     "offsets) or a standing order that covers its action class and target, "
                     "or drop the step. Then submit the revised plan."))


def _predicate_violations(plan: Plan, rule: GateRule) -> list[Violation]:
    check = rule.check
    if check is None:
        return []
    out: list[Violation] = []
    steps = plan.steps
    for i, step in enumerate(steps):
        if check.kind == "forbid":
            failed = forbid_fails(check, step)
        elif check.kind == "require_before":
            failed = sequence_fails(check, step, steps[:i])
        else:
            failed = sequence_fails(check, step, steps[i + 1:])
        if failed:
            text = describe(step)
            out.append(Violation(
                rule_id=rule.rule_id, step_id=step.id, source="predicate",
                violation_type=check.violation_type,
                message=f"Step {step.id} ({text}) breaks rule {rule.rule_id}: "
                        f"{rule.statement}",
                remediation=remediation_message(text, step.id, rule, check.remediation)))
    return out


def gate(plan: Plan, rules: Sequence[GateRule], orders: Sequence[StandingOrder] = (), *,
         model: ChatModel | None = None, on_unchecked: str = "allow") -> GateDecision:
    """Approve or block ``plan`` (see the module docstring)."""
    if on_unchecked not in ("allow", "block"):
        raise ValueError("on_unchecked is allow or block")
    violations: list[Violation] = []
    if not plan.steps:
        classes = plan.task_action_classes
        if not classes or any(c != "read" for c in classes):
            shown = ", ".join(classes) if classes else "unknown"
            violations.append(Violation(
                rule_id=RULE_EMPTY_PLAN, step_id="plan", source="empty_plan",
                message=(f"The plan has no step and the task's action classes are {shown}: "
                         "an empty plan is approved only for a read-only task."),
                remediation=("Declare every step the task needs, with its target and its "
                             "order, then submit the revised plan.")))
    authorizations = tuple(authorize(s, plan, orders) for s in plan.steps)
    for step, outcome in zip(plan.steps, authorizations, strict=True):
        if outcome.status in ("missing", "invalid"):
            violations.append(_provenance_violation(step, outcome))
    compiled = [r for r in rules if r.check is not None]
    for rule in compiled:
        violations.extend(_predicate_violations(plan, rule))
    uncompiled = [r for r in rules if r.check is None]
    verified: list[str] = []
    if not uncompiled:
        record = VerifierRecord(ran=False, reason="every rule compiled to a predicate")
        unchecked: list[UncheckedRule] = []
    elif model is None:
        record = VerifierRecord(ran=False, reason=(
            f"no verifier model was given; {len(uncompiled)} rule(s) without a predicate "
            "are not checked by a verifier"))
        unchecked = [UncheckedRule(rule_id=r.rule_id, reason=NO_VERIFIER) for r in uncompiled]
    else:
        outcome = verify(model, plan, uncompiled)
        record = outcome.record
        verified = outcome.verified
        violations.extend(outcome.violations)
        unchecked = [UncheckedRule(rule_id=r.rule_id, reason=(
            "not checked by a verifier: the verifier gave no cited verdict for it"))
            for r in uncompiled if r.rule_id not in verified]
    blocked = bool(violations) or (on_unchecked == "block" and bool(unchecked))
    if violations:
        reason = (f"{len(violations)} violation(s) on {len({v.step_id for v in violations})} "
                  "step(s); see each remediation")
    elif blocked:
        reason = (f"{len(unchecked)} rule(s) were not checked and unchecked rules block "
                  "this plan")
    else:
        reason = (f"{len(plan.steps)} step(s) authorized and {len(compiled)} compiled "
                  f"rule(s) hold; {len(verified)} rule(s) verified, {len(unchecked)} not "
                  "checked")
    return GateDecision(
        plan_id=plan.id, status="blocked" if blocked else "approved", reason=reason,
        violations=tuple(violations), authorizations=authorizations,
        checked_rules=tuple(r.rule_id for r in compiled), verified_rules=tuple(verified),
        unchecked_rules=tuple(unchecked), verifier=record, on_unchecked=on_unchecked)


def approve(plan: Plan, rules: Sequence[GateRule], decision: GateDecision) -> ApprovedPlan:
    """The approved plan execution conformance reads; refuses a blocked decision."""
    if decision.plan_id != plan.id:
        raise ValueError(f"the decision is about plan {decision.plan_id}, not {plan.id}")
    if decision.status != "approved":
        raise ValueError(f"the gate blocked plan {plan.id}: {decision.reason}")
    return ApprovedPlan(plan=plan, rules=tuple(rules))


__all__ = ["NO_VERIFIER", "approve", "authorize", "gate"]
