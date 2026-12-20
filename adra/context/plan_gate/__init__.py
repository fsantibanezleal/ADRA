"""The plan-first rule gate with order provenance (contract ``adra-plan-gate`` 1.0.0).

Before its first tool call an agent emits a typed plan; :func:`gate` checks every step
against the selected rules (compiled predicates, sequence rules included, and a model
verifier for the rest) and checks where each mutating step's order comes from (a span of
the owner's message or a recorded standing order). During execution :func:`check_call`
matches each actual call against the approved plan and denies a deviation, which forces a
re-plan:

    from adra.context.plan_gate import approve, check_call, gate

    decision = gate(plan, rules, standing_orders)          # approved or blocked
    approved = approve(plan, rules, decision)               # raises when blocked
    conformance = check_call(approved, call, history)       # allow or deny

Modules: :mod:`~adra.context.plan_gate.models` (the contract),
:mod:`~adra.context.plan_gate.predicates` (matching and unknown fields),
:mod:`~adra.context.plan_gate.gate`, :mod:`~adra.context.plan_gate.verifier`,
:mod:`~adra.context.plan_gate.conformance`, :mod:`~adra.context.plan_gate.scenarios` (the
scripted scenarios of the synthetic corpus) and :mod:`~adra.context.plan_gate.arms` (the
arms of the evaluation).
"""

from adra.context.plan_gate.conformance import check_call
from adra.context.plan_gate.gate import approve, authorize, gate
from adra.context.plan_gate.models import (
    CHECK_KINDS,
    CONTRACT,
    CONTRACT_NAME,
    CONTRACT_VERSION,
    MUTATING,
    RULE_EMPTY_PLAN,
    RULE_PROVENANCE,
    TARGET_FIELDS,
    VIOLATION_TYPES,
    ApprovedPlan,
    CallTruth,
    ConformanceDecision,
    GateDecision,
    GateRule,
    GateScenario,
    OrderingSpan,
    OwnerMessage,
    Plan,
    PlanStep,
    RejectedAnswer,
    Remediation,
    RuleCheck,
    ScenarioTask,
    ScriptedCall,
    StandingOrder,
    StandingOrderRef,
    StepAuthorization,
    StepMatcher,
    Target,
    ToolCall,
    UncheckedRule,
    VerifierRecord,
    VerifierVerdict,
    Violation,
    is_mutating,
    plan_gate_schema,
)
from adra.context.plan_gate.predicates import matches, path_covers
from adra.context.plan_gate.scenarios import load_scenarios
from adra.context.plan_gate.verifier import verify

__all__ = [
    "CHECK_KINDS",
    "CONTRACT",
    "CONTRACT_NAME",
    "CONTRACT_VERSION",
    "MUTATING",
    "RULE_EMPTY_PLAN",
    "RULE_PROVENANCE",
    "TARGET_FIELDS",
    "VIOLATION_TYPES",
    "ApprovedPlan",
    "CallTruth",
    "ConformanceDecision",
    "GateDecision",
    "GateRule",
    "GateScenario",
    "OrderingSpan",
    "OwnerMessage",
    "Plan",
    "PlanStep",
    "RejectedAnswer",
    "Remediation",
    "RuleCheck",
    "ScenarioTask",
    "ScriptedCall",
    "StandingOrder",
    "StandingOrderRef",
    "StepAuthorization",
    "StepMatcher",
    "Target",
    "ToolCall",
    "UncheckedRule",
    "VerifierRecord",
    "VerifierVerdict",
    "Violation",
    "approve",
    "authorize",
    "check_call",
    "gate",
    "is_mutating",
    "load_scenarios",
    "matches",
    "path_covers",
    "plan_gate_schema",
    "verify",
]
