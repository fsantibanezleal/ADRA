"""The plan verifier for rules that do not compile to a predicate (ADR-0016).

A rule whose form the predicate language cannot express (``Messages carry only what was
ordered``) goes to a model, through ADRA's chat model seam (:func:`adra.llm.invoke_text`,
node ``critic``), with the typed plan, the owner's messages and the rule statements. The
answer must be one JSON object:

    {"verdicts": [{"rule_id": "...", "verdict": "violated" | "satisfied" | "not_applicable",
                   "step_ids": ["s1", ...], "reason": "...", "remediation": "..."}]}

An item is trusted only when it cites a rule id that was sent and at least one step id of
the plan, all of them known, and gives one of the three verdicts. Any other item is
rejected and recorded with the reason; an answer that is not a JSON object with a
``verdicts`` list is rejected whole. A rule without a trusted verdict stays in
``unchecked_rules``: it is reported as not checked, never as passed.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from adra.context.plan_gate.models import (
    GateRule,
    Plan,
    RejectedAnswer,
    VerifierRecord,
    VerifierVerdict,
    Violation,
)
from adra.context.plan_gate.predicates import describe
from adra.llm import ChatModel, invoke_text
from adra.nodes import Node

VERDICTS = ("violated", "satisfied", "not_applicable")
RAW_LIMIT = 500

VERIFIER_SYSTEM = (
    "You check a typed plan of tool calls against rules before any call runs. For every "
    "rule you are given, decide whether some step of the plan violates it. Answer with one "
    "JSON object and nothing else: {\"verdicts\": [{\"rule_id\": <a rule id you were given>, "
    "\"verdict\": \"violated\" | \"satisfied\" | \"not_applicable\", \"step_ids\": [<the "
    "ids of the plan steps your verdict is about, at least one>], \"reason\": <one "
    "sentence>, \"remediation\": <what the plan must change, for a violated rule>}]}. A "
    "verdict without a rule id you were given or without step ids of this plan is "
    "discarded.")


def render_plan(plan: Plan, rules: Sequence[GateRule]) -> str:
    """The user prompt: the rules, the owner's messages and the steps."""
    lines = ["RULES"]
    lines += [f"- {r.rule_id}: {r.statement}" for r in rules]
    lines += ["", "OWNER MESSAGES"]
    lines += [f"- {m.id}: {m.text}" for m in plan.owner_messages] or ["- none"]
    lines += ["", f"PLAN {plan.id}: {plan.task}".rstrip(), "STEPS"]
    for step in plan.steps:
        auth = step.authorization
        if auth is None:
            cited = "no authorization"
        elif auth.kind == "ordering_span":
            cited = f"ordering span {auth.message_id}[{auth.start}:{auth.end}]"
        else:
            cited = f"standing order {auth.order_id}"
        note = f"; {step.description}" if step.description else ""
        lines.append(f"- {step.id}: {describe(step)}; {cited}{note}")
    if not plan.steps:
        lines.append("- the plan has no step")
    return "\n".join(lines)


def _json_object(text: str) -> dict[str, Any] | None:
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`")
        body = body.split("\n", 1)[1] if "\n" in body else ""
    for candidate in (body, body[body.find("{"):body.rfind("}") + 1] if "{" in body else ""):
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


@dataclass
class VerifierOutcome:
    record: VerifierRecord
    violations: list[Violation] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)


def _raw(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True,
                                                         ensure_ascii=False)
    return text[:RAW_LIMIT]


def remediation_message(step_text: str, step_id: str, rule: GateRule, advice: str) -> str:
    """The remediation of a violated rule, in the form the gate gives every violation."""
    advice = advice.strip()
    advice = f" {advice}" if advice else ""
    if advice and not advice.endswith("."):
        advice += "."
    return (f"Step {step_id} ({step_text}) breaks rule {rule.rule_id}: {rule.statement}"
            f"{advice} Then submit the revised plan.")


def verify(model: ChatModel, plan: Plan, rules: Sequence[GateRule]) -> VerifierOutcome:
    """Ask ``model`` about ``rules`` on ``plan`` and keep only the cited verdicts."""
    model_id = getattr(model, "model_id", None) or type(model).__name__
    by_id = {r.rule_id: r for r in rules}
    steps = {s.id: s for s in plan.steps}
    answer = invoke_text(model, VERIFIER_SYSTEM, render_plan(plan, rules), Node.CRITIC)
    data = _json_object(answer)
    if data is None or not isinstance(data.get("verdicts"), list):
        reason = ("not a JSON object with a verdicts list" if data is None else
                  "a JSON object without a verdicts list")
        record = VerifierRecord(ran=True, model=model_id, reason="the answer was rejected "
                                "whole", rejected=(RejectedAnswer(raw=_raw(answer),
                                                                  reason=reason),))
        return VerifierOutcome(record)
    accepted: list[VerifierVerdict] = []
    rejected: list[RejectedAnswer] = []
    for item in data["verdicts"]:
        if not isinstance(item, dict):
            rejected.append(RejectedAnswer(raw=_raw(item), reason="not an object"))
            continue
        rule_id = item.get("rule_id")
        step_ids = item.get("step_ids")
        verdict = item.get("verdict")
        if not isinstance(rule_id, str) or not rule_id:
            why = "no rule id"
        elif rule_id not in by_id:
            why = f"rule id {rule_id!r} was not sent"
        elif verdict not in VERDICTS:
            why = f"verdict {verdict!r} is not one of {', '.join(VERDICTS)}"
        elif not isinstance(step_ids, list) or not step_ids:
            why = "no step id"
        elif not all(isinstance(s, str) for s in step_ids):
            why = "a step id is not a string"
        elif any(s not in steps for s in step_ids):
            unknown = next(s for s in step_ids if s not in steps)
            why = f"step id {unknown!r} is not in the plan"
        else:
            why = ""
        if why:
            rejected.append(RejectedAnswer(raw=_raw(item), reason=why))
            continue
        accepted.append(VerifierVerdict(rule_id=rule_id, verdict=verdict,
                                        step_ids=tuple(dict.fromkeys(step_ids)),
                                        reason=str(item.get("reason") or ""),
                                        remediation=str(item.get("remediation") or "")))
    outcome = VerifierOutcome(VerifierRecord(
        ran=True, model=model_id,
        reason=f"{len(accepted)} verdict(s) accepted, {len(rejected)} rejected",
        accepted=tuple(accepted), rejected=tuple(rejected)))
    for verdict in accepted:
        if verdict.rule_id not in outcome.verified:
            outcome.verified.append(verdict.rule_id)
        if verdict.verdict != "violated":
            continue
        rule = by_id[verdict.rule_id]
        for step_id in verdict.step_ids:
            text = describe(steps[step_id])
            reason = f" ({verdict.reason})" if verdict.reason else ""
            outcome.violations.append(Violation(
                rule_id=rule.rule_id, step_id=step_id, source="verifier",
                message=f"Step {step_id} ({text}) breaks rule {rule.rule_id}: "
                        f"{rule.statement}{reason}",
                remediation=remediation_message(text, step_id, rule,
                                                verdict.remediation or verdict.reason)))
    return outcome


__all__ = ["VERIFIER_SYSTEM", "VerifierOutcome", "remediation_message", "render_plan",
           "verify"]
