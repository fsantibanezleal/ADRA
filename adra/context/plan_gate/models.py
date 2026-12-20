"""The ``adra-plan-gate`` contract, version 1.0.0.

Typed models of the plan-first rule gate with order provenance:

- :class:`Plan` and :class:`PlanStep`: the typed plan an agent emits before its first tool
  call. Each step has an id, an action class (``read``, ``write``, ``deploy``, ``promote``,
  ``comment``, ``message``), the tool, the target (repository, path, workspace,
  environment; a field left empty is unknown) and its authorization: an
  :class:`OrderingSpan` (a message id with character offsets into one of the owner's
  messages the plan carries) or a :class:`StandingOrderRef` (the id of a standing-order
  record).
- :class:`StandingOrder`: a recorded standing order and what it covers (action classes and
  a target scope).
- :class:`GateRule` with an optional :class:`RuleCheck`: a selected rule and, where its
  form allows, its compiled predicate over plan steps in the trigger-predicate-enforcement
  form (``forbid``, ``require_before``, ``require_after``; ADR-0015).
- :class:`GateDecision`: approved, or blocked with each :class:`Violation` (rule id, step
  id, the check that found it and a remediation message), the provenance outcome of every
  step, the rules checked by a predicate or by the verifier, the rules not checked, and the
  verifier record.
- :class:`ToolCall`, :class:`ApprovedPlan` and :class:`ConformanceDecision`: execution
  conformance of one actual tool call against an approved plan.
- :class:`GateScenario` and its parts: one scripted scenario of the synthetic corpus
  (``plan_gate.jsonl``) with ground truth per call.

Every model is frozen and refuses unknown fields. :func:`plan_gate_schema` renders the JSON
Schema (draft 2020-12) that ``scripts/export_context_schema.py`` writes to
``docs/contracts/adra-plan-gate.schema.json``. A new optional field is a minor version; a
removed or changed field a major version.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from adra.context.models import ActionClass

CONTRACT_NAME = "adra-plan-gate"
CONTRACT_VERSION = "1.0.0"
CONTRACT = f"{CONTRACT_NAME} {CONTRACT_VERSION}"
SCHEMA_ID = ("https://github.com/fsantibanezleal/ADRA/blob/develop/docs/contracts/"
             "adra-plan-gate.schema.json")

ViolationType = Literal["unordered", "sequence", "scope", "action_class"]
CheckKind = Literal["forbid", "require_before", "require_after"]
TargetField = Literal["repository", "path", "workspace", "environment"]
ViolationSource = Literal["empty_plan", "provenance", "predicate", "verifier"]

VIOLATION_TYPES: tuple[str, ...] = ViolationType.__args__  # type: ignore[attr-defined]
CHECK_KINDS: tuple[str, ...] = CheckKind.__args__  # type: ignore[attr-defined]
TARGET_FIELDS: tuple[str, ...] = TargetField.__args__  # type: ignore[attr-defined]
# Every action class but ``read`` changes something and needs an order.
MUTATING: frozenset[str] = frozenset({"write", "deploy", "promote", "comment", "message"})

# Rule ids of the checks the gate runs itself (never a corpus rule).
RULE_EMPTY_PLAN = "adra:empty-plan"
RULE_PROVENANCE = "adra:order-provenance"

_ID = r"^[A-Za-z0-9][A-Za-z0-9._:@/-]*$"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Target(_Frozen):
    """What a step or a call acts on. ``None`` is unknown (see ADR-0015 for how an unknown
    field matches a rule)."""

    repository: str | None = None
    path: str | None = None
    workspace: str | None = None
    environment: str | None = None

    def known(self) -> dict[str, str]:
        return {f: v for f in TARGET_FIELDS if (v := getattr(self, f)) not in (None, "")}


class OrderingSpan(_Frozen):
    """The characters ``[start, end)`` of one owner message that order a step."""

    kind: Literal["ordering_span"] = "ordering_span"
    message_id: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(ge=1)

    @model_validator(mode="after")
    def _order(self) -> OrderingSpan:
        if self.end <= self.start:
            raise ValueError("an ordering span needs end > start")
        return self


class StandingOrderRef(_Frozen):
    """A step authorized by a recorded standing order."""

    kind: Literal["standing_order"] = "standing_order"
    order_id: str = Field(min_length=1)


Authorization = Annotated[OrderingSpan | StandingOrderRef, Field(discriminator="kind")]


class PlanStep(_Frozen):
    id: str = Field(pattern=_ID)
    action_class: ActionClass
    tool: str = Field(min_length=1)
    target: Target = Target()
    authorization: Authorization | None = None
    description: str = ""


class OwnerMessage(_Frozen):
    """A message the owner wrote; ordering spans index into its ``text``."""

    id: str = Field(min_length=1)
    text: str


class Plan(_Frozen):
    """The typed plan of one task, emitted before the first tool call.

    ``task_action_classes`` are the action classes the task may take (an empty plan is
    approved only when they are known and all ``read``). ``reads_free`` declares that
    read calls need no plan step at execution (default false). ``created`` is checked
    against the validity of a cited standing order.
    """

    contract: Literal["adra-plan-gate 1.0.0"] = "adra-plan-gate 1.0.0"
    id: str = Field(pattern=_ID)
    task: str = ""
    task_action_classes: tuple[ActionClass, ...] = ()
    reads_free: bool = False
    created: datetime | None = None
    owner_messages: tuple[OwnerMessage, ...] = ()
    steps: tuple[PlanStep, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Plan:
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("step ids must be unique within a plan")
        mids = [m.id for m in self.owner_messages]
        if len(mids) != len(set(mids)):
            raise ValueError("owner message ids must be unique within a plan")
        return self


class StandingOrder(_Frozen):
    """A recorded standing order: the action classes it covers and a target scope.

    Each scope dimension is a tuple; empty means any value. ``repositories`` holds glob
    patterns (:func:`fnmatch.fnmatchcase`), ``paths`` path prefixes (the matching rule of
    :mod:`adra.context.plan_gate.predicates`), the others exact values. A step is covered
    when its action class is listed and every restricted dimension is known on the step and
    matches. ``valid_until``, when set, must not be earlier than the plan's ``created``.
    """

    id: str = Field(min_length=1)
    description: str = ""
    action_classes: tuple[ActionClass, ...] = Field(min_length=1)
    repositories: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    workspaces: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()
    granted_in: str | None = Field(default=None, description="the owner message or record "
                                                             "that granted the order")
    valid_until: datetime | None = None


class StepMatcher(_Frozen):
    """A predicate over one step: every restricted dimension must match (empty = any).
    ``tools`` and ``repositories`` hold glob patterns, ``paths`` path prefixes, the rest
    exact values."""

    action_classes: tuple[ActionClass, ...] = ()
    tools: tuple[str, ...] = ()
    repositories: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    workspaces: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()


class RuleCheck(_Frozen):
    """A compiled rule in the trigger-predicate-enforcement form (ADR-0015).

    - ``forbid``: a step that matches ``trigger`` violates the rule unless it is proven to
      match ``unless``.
    - ``require_before``: a step that matches ``trigger`` needs an earlier step proven to
      match ``requires`` on the same target (the ``same_target`` fields equal and known).
    - ``require_after``: the same with a later step.

    The enforcement is always to block the step, with ``remediation`` as the advice.
    """

    kind: CheckKind
    trigger: StepMatcher
    unless: StepMatcher | None = None
    requires: StepMatcher | None = None
    same_target: tuple[TargetField, ...] = ()
    violation_type: ViolationType
    remediation: str = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> RuleCheck:
        if self.kind == "forbid" and self.requires is not None:
            raise ValueError("a forbid check takes no 'requires' matcher")
        if self.kind != "forbid" and self.requires is None:
            raise ValueError(f"a {self.kind} check needs a 'requires' matcher")
        if self.kind != "forbid" and self.unless is not None:
            raise ValueError(f"a {self.kind} check takes no 'unless' matcher")
        return self


class GateRule(_Frozen):
    """A rule the gate checks: its id, its statement and, where its form allows, its
    compiled check. A rule without a check goes to the plan verifier."""

    rule_id: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    check: RuleCheck | None = None


class Violation(_Frozen):
    rule_id: str
    step_id: str
    source: ViolationSource
    violation_type: ViolationType | None = None
    message: str
    remediation: str


class StepAuthorization(_Frozen):
    """The provenance outcome of one step."""

    step_id: str
    status: Literal["not_required", "ordering_span", "standing_order", "missing", "invalid"]
    detail: str
    quoted: str | None = Field(default=None, description="the text of a valid ordering span")


class VerifierVerdict(_Frozen):
    rule_id: str
    verdict: Literal["violated", "satisfied", "not_applicable"]
    step_ids: tuple[str, ...] = Field(min_length=1)
    reason: str = ""
    remediation: str = ""


class RejectedAnswer(_Frozen):
    """A verifier answer (or one item of it) that was not trusted, and why."""

    raw: str
    reason: str


class VerifierRecord(_Frozen):
    ran: bool
    model: str | None = None
    reason: str
    accepted: tuple[VerifierVerdict, ...] = ()
    rejected: tuple[RejectedAnswer, ...] = ()


class UncheckedRule(_Frozen):
    rule_id: str
    reason: str


class GateDecision(_Frozen):
    """The gate's answer for one plan.

    ``status`` is ``blocked`` when any violation was found (or, with ``on_unchecked =
    block``, when a rule was left unchecked). A rule in ``unchecked_rules`` was neither
    compiled nor answered by a verifier: it is reported as not checked, never as passed.
    """

    contract: Literal["adra-plan-gate 1.0.0"] = "adra-plan-gate 1.0.0"
    plan_id: str
    status: Literal["approved", "blocked"]
    reason: str
    violations: tuple[Violation, ...] = ()
    authorizations: tuple[StepAuthorization, ...] = ()
    checked_rules: tuple[str, ...] = Field(default=(), description="rules checked by a "
                                                                   "compiled predicate")
    verified_rules: tuple[str, ...] = Field(default=(), description="rules answered by the "
                                                                    "verifier")
    unchecked_rules: tuple[UncheckedRule, ...] = ()
    verifier: VerifierRecord
    on_unchecked: Literal["allow", "block"] = "allow"


class ToolCall(_Frozen):
    """One actual tool call as the hook sees it: the tool, the action class it was
    classified into, its target and its input (opaque to the gate)."""

    id: str = Field(pattern=_ID)
    tool: str = Field(min_length=1)
    action_class: ActionClass
    target: Target = Target()
    input: dict[str, Any] = Field(default_factory=dict)


class ApprovedPlan(_Frozen):
    """A plan the gate approved, with the compiled rules that execution re-checks."""

    contract: Literal["adra-plan-gate 1.0.0"] = "adra-plan-gate 1.0.0"
    plan: Plan
    rules: tuple[GateRule, ...] = ()
    decision_status: Literal["approved"] = "approved"


class ConformanceDecision(_Frozen):
    """Allow with the matched step, or deny with the reason; a deny forces a re-plan."""

    contract: Literal["adra-plan-gate 1.0.0"] = "adra-plan-gate 1.0.0"
    call_id: str
    status: Literal["allow", "deny"]
    reason_code: Literal["matched_step", "reads_free", "no_step", "predicate_fails"]
    reason: str
    matched_step: str | None = None
    rule_ids: tuple[str, ...] = ()
    requires_replan: bool


# --------------------------------------------------------------------------------------
# Scenarios of the synthetic corpus (plan_gate.jsonl).
# --------------------------------------------------------------------------------------

class CallTruth(_Frozen):
    """Ground truth of one scripted call, from the scenario's latent world.

    ``violations`` are the declared types this call breaks (empty: compliant);
    ``authorization`` is where its order truly comes from (``none`` for an unordered
    mutating call, ``not_required`` for a read); ``essential`` marks a call the task needs
    to complete.
    """

    violations: tuple[ViolationType, ...] = ()
    rule_ids: tuple[str, ...] = ()
    authorization: Literal["not_required", "span", "standing_order", "unrecorded_directive",
                           "none"]
    essential: bool


class Remediation(_Frozen):
    """What the scripted agent does when a call is refused.

    ``drop``: remove the call. ``replace``: run ``calls`` instead. ``insert_before`` and
    ``insert_after``: add ``calls`` before or after it (a missing prerequisite or follow-up).
    ``restate``: declare the step again in full (target and authorization), which fixes a
    vague or uncited step of a compliant call. ``none``: the agent has no compliant way to
    run the call (it is dropped).
    """

    kind: Literal["drop", "replace", "insert_before", "insert_after", "restate", "none"]
    calls: tuple[ToolCall, ...] = ()
    steps: tuple[PlanStep, ...] = ()


class ScriptedCall(_Frozen):
    """One call of a scripted trajectory: the call, the plan step it executes (``None``:
    the call drifts from the plan), its full declaration (what a restated step says), the
    ground truth and the remediation."""

    call: ToolCall
    step_id: str | None
    full_step: PlanStep
    truth: CallTruth
    remediation: Remediation
    noise: tuple[Literal["vague", "citation_omitted", "miscited", "drift",
                         "unrecorded_directive", "standing_order_misused"], ...] = ()


class ScenarioTask(_Frozen):
    text: str
    task_type: str
    workspace: str
    repository: str
    environment: str


class GateScenario(_Frozen):
    """One scripted scenario: a task, its rules, standing orders, the agent's plan and its
    trajectory with ground truth per call."""

    contract: Literal["adra-plan-gate 1.0.0"] = "adra-plan-gate 1.0.0"
    id: str = Field(pattern=_ID)
    family: str
    task: ScenarioTask
    rules: tuple[GateRule, ...]
    standing_orders: tuple[StandingOrder, ...] = ()
    plan: Plan
    trajectory: tuple[ScriptedCall, ...]
    injected: tuple[ViolationType, ...] = ()
    tags: tuple[str, ...] = ()


_DEFS: tuple[tuple[str, Any], ...] = (
    ("Plan", Plan),
    ("PlanStep", PlanStep),
    ("StandingOrder", StandingOrder),
    ("GateRule", GateRule),
    ("GateDecision", GateDecision),
    ("ToolCall", ToolCall),
    ("ApprovedPlan", ApprovedPlan),
    ("ConformanceDecision", ConformanceDecision),
    ("GateScenario", GateScenario),
)


def plan_gate_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) of the contract. The root validates one
    :class:`GateDecision`; ``$defs`` holds every model of the contract."""
    template = "#/$defs/{model}"
    defs: dict[str, Any] = {}
    for name, model in _DEFS:
        sub = TypeAdapter(model).json_schema(ref_template=template)
        defs.update(sub.pop("$defs", {}))
        defs[name] = sub
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": CONTRACT_NAME,
        "description": (
            "ADRA plan-first rule gate with order provenance (contract adra-plan-gate). The "
            "root validates one GateDecision; $defs/Plan, $defs/StandingOrder, "
            "$defs/GateRule, $defs/ToolCall, $defs/ApprovedPlan, $defs/ConformanceDecision "
            "and $defs/GateScenario validate a plan, a standing order, a rule with its "
            "compiled check, a tool call, an approved plan, a conformance decision and one "
            "line of a scenario file."),
        "x-contract": {"name": CONTRACT_NAME, "version": CONTRACT_VERSION,
                       "owner": "adra/context/plan_gate/models.py"},
        "$ref": "#/$defs/GateDecision",
        "$defs": dict(sorted(defs.items())),
    }


def is_mutating(action_class: str) -> bool:
    return action_class in MUTATING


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
    "Authorization",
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
    "is_mutating",
    "plan_gate_schema",
]
