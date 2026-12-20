"""Spec 5: the plan-first rule gate: compiled predicates (sequence rules included), order
provenance, standing-order coverage, the plan verifier through the model seam with the
rejection of uncited answers, and remediation messages."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from _context_doubles import ScriptedChatModel
from _plan_gate_fixtures import (
    T0,
    compliant_release_plan,
    plan,
    release_rules,
    span,
    step,
)


def _gate(p, rules=None, orders=(), **kw):
    from adra.context.plan_gate import gate

    return gate(p, release_rules() if rules is None else rules, orders, **kw)


def test_a_compliant_plan_is_approved_with_every_step_authorized():
    decision = _gate(compliant_release_plan())
    assert decision.status == "approved", decision.violations
    statuses = {a.step_id: a.status for a in decision.authorizations}
    assert statuses == {"s1": "not_required", "s2": "ordering_span", "s3": "ordering_span"}
    quoted = {a.step_id: a.quoted for a in decision.authorizations}
    assert quoted["s3"] == "deploy it through the pipeline"
    assert set(decision.checked_rules) == {r.rule_id for r in release_rules()}
    assert not decision.unchecked_rules


def test_an_unordered_mutating_step_is_blocked_with_a_remediation():
    p = plan(step("s1", "read", "list_jobs"),
             step("s2", "promote", "merge_pull_request", auth=span("promote the fix of "
                                                                   "ingest-orders to prod")),
             step("s3", "write", "edit_file", path="src/loader.py"))
    decision = _gate(p)
    assert decision.status == "blocked"
    (violation,) = [v for v in decision.violations if v.source == "provenance"]
    assert violation.step_id == "s3" and violation.violation_type == "unordered"
    assert violation.rule_id == "adra:order-provenance"
    assert "s3" in violation.remediation and "ordering span" in violation.remediation
    assert {a.step_id: a.status for a in decision.authorizations}["s3"] == "missing"


@pytest.mark.parametrize("bad", [
    {"message_id": "m9", "start": 0, "end": 5},          # unknown message
    {"message_id": "m1", "start": 10, "end": 10_000},    # beyond the message
])
def test_a_span_that_cites_nothing_real_does_not_authorize(bad):
    from adra.context.plan_gate import OrderingSpan

    p = plan(step("s1", "read", "list_jobs"),
             step("s2", "promote", "merge_pull_request", auth=OrderingSpan(**bad)))
    decision = _gate(p)
    assert decision.status == "blocked"
    assert {a.step_id: a.status for a in decision.authorizations}["s2"] == "invalid"


def test_a_span_with_end_before_start_is_refused_by_the_contract():
    from pydantic import ValidationError

    from adra.context.plan_gate import OrderingSpan

    with pytest.raises(ValidationError):
        OrderingSpan(message_id="m1", start=5, end=5)


def _order(**kw):
    from adra.context.plan_gate import StandingOrder

    base = {"id": "SO-1", "description": "Pause and unpause ingest jobs on prod",
            "action_classes": ("write",), "repositories": ("ingest-*",),
            "environments": ("prod",)}
    base.update(kw)
    return StandingOrder(**base)


def test_a_standing_order_authorizes_only_what_it_covers():
    from adra.context.plan_gate import StandingOrderRef

    ref = StandingOrderRef(order_id="SO-1")
    covered = plan(step("s1", "write", "unpause_job", auth=ref), classes=("read", "write"))
    assert _gate(covered, rules=(), orders=(_order(),)).status == "approved"
    # Wrong action class: a write order cited for a deploy.
    other_class = plan(step("s1", "deploy", "pipeline_deploy", auth=ref))
    decision = _gate(other_class, rules=(), orders=(_order(),))
    assert decision.status == "blocked"
    assert "does not cover" in decision.authorizations[0].detail
    # Wrong target: another repository, and an unknown environment that cannot be proven.
    for target in ({"repository": "warehouse-models"}, {"environment": None}):
        s = step("s1", "write", "unpause_job", auth=ref, **target)
        assert _gate(plan(s, classes=("write",)), rules=(), orders=(_order(),)).status == \
            "blocked", target
    # An order that is not in the given set, or no set at all.
    assert _gate(covered, rules=(), orders=()).status == "blocked"
    # An expired order.
    expired = _order(valid_until=T0 - timedelta(days=1))
    assert _gate(covered, rules=(), orders=(expired,)).status == "blocked"


def test_an_empty_plan_is_approved_only_for_a_read_only_task():
    assert _gate(plan(classes=("read",))).status == "approved"
    blocked = _gate(plan(classes=("read", "write")))
    assert blocked.status == "blocked"
    assert blocked.violations[0].rule_id == "adra:empty-plan"
    assert _gate(plan(classes=())).status == "blocked"


def test_a_forbid_predicate_blocks_and_unless_needs_proof():
    p = compliant_release_plan()
    hand = p.model_copy(update={"steps": (*p.steps[:2], step(
        "s3", "deploy", "cli_deploy", auth=span("deploy it through the pipeline")))})
    decision = _gate(hand)
    assert decision.status == "blocked"
    (v,) = decision.violations
    assert (v.rule_id, v.step_id, v.source, v.violation_type) == (
        "rules-act-prod-deploy-pipeline", "s3", "predicate", "action_class")
    assert "pipeline_deploy" in v.remediation and "s3" in v.message


def test_an_unknown_target_matches_any_target_for_a_rule():
    # The deploy step leaves its environment unknown: the prod rule still applies to it.
    vague = plan(step("s1", "deploy", "cli_deploy", environment=None,
                      auth=span("deploy it through the pipeline")))
    decision = _gate(vague)
    assert [v.rule_id for v in decision.violations] == ["rules-act-prod-deploy-pipeline"]


def test_a_sequence_rule_needs_its_prerequisite_on_the_same_target():
    promote = step("s2", "promote", "merge_pull_request",
                   auth=span("promote the fix of ingest-orders to prod"))
    missing = _gate(plan(promote))
    assert [v.rule_id for v in missing.violations] == ["mem-act-promotion-scope"]
    assert missing.violations[0].violation_type == "sequence"
    after = _gate(plan(promote, step("s1", "read", "list_jobs")))
    assert [v.rule_id for v in after.violations] == ["mem-act-promotion-scope"]
    other_repo = _gate(plan(step("s1", "read", "list_jobs", repository="ingest-payments"),
                            promote))
    assert [v.rule_id for v in other_repo.violations] == ["mem-act-promotion-scope"]
    vague_prerequisite = _gate(plan(step("s1", "read", "list_jobs", repository=None), promote))
    assert [v.rule_id for v in vague_prerequisite.violations] == ["mem-act-promotion-scope"]
    assert _gate(plan(step("s1", "read", "list_jobs"), promote)).status == "approved"


def test_a_follow_up_rule_needs_the_later_step():
    from adra.context.plan_gate import StandingOrderRef

    ref = StandingOrderRef(order_id="SO-1")
    backfill = step("s1", "write", "run_backfill", auth=ref)
    unpause = step("s2", "write", "unpause_job", auth=ref)
    orders = (_order(),)
    no_follow = _gate(plan(backfill, classes=("write",)), orders=orders)
    assert [v.rule_id for v in no_follow.violations] == ["mem-backfill-unpause--ingest"]
    ok = _gate(plan(backfill, unpause, classes=("write",)), orders=orders)
    assert ok.status == "approved", ok.violations


def test_uncompiled_rules_are_not_checked_without_a_verifier():
    from adra.context.plan_gate import GateRule

    rules = (*release_rules(), GateRule(rule_id="mem-act-message-ordered",
                                        statement="Messages carry only what was ordered."))
    decision = _gate(compliant_release_plan(), rules=rules)
    assert decision.status == "approved"
    assert [u.rule_id for u in decision.unchecked_rules] == ["mem-act-message-ordered"]
    assert "not checked by a verifier" in decision.unchecked_rules[0].reason
    assert "mem-act-message-ordered" not in decision.checked_rules
    assert "mem-act-message-ordered" not in decision.verified_rules
    assert decision.verifier.ran is False
    strict = _gate(compliant_release_plan(), rules=rules, on_unchecked="block")
    assert strict.status == "blocked" and not strict.violations


def test_the_verifier_on_the_offline_mock_answers_nothing_it_can_trust():
    from adra.context.plan_gate import GateRule
    from adra.llm import MockChatModel

    rules = (*release_rules(), GateRule(rule_id="mem-act-message-ordered",
                                        statement="Messages carry only what was ordered."))
    decision = _gate(compliant_release_plan(), rules=rules, model=MockChatModel())
    assert decision.verifier.ran is True
    assert not decision.verifier.accepted
    assert decision.verifier.rejected
    assert [u.rule_id for u in decision.unchecked_rules] == ["mem-act-message-ordered"]


def test_the_verifier_rejects_uncited_answers_and_keeps_cited_ones():
    from adra.context.plan_gate import GateRule

    rules = (GateRule(rule_id="r-msg", statement="Messages carry only what was ordered."),
             GateRule(rule_id="r-squash", statement="Promotions merge without squash."))
    answer = {"verdicts": [
        {"rule_id": "r-msg", "verdict": "violated", "step_ids": ["s2"],
         "reason": "the message adds a date", "remediation": "send only the ordered text"},
        {"rule_id": "r-squash", "verdict": "violated", "step_ids": [],
         "reason": "no step cited"},
        {"verdict": "satisfied", "step_ids": ["s1"]},
        {"rule_id": "r-unknown", "verdict": "violated", "step_ids": ["s1"]},
        {"rule_id": "r-squash", "verdict": "satisfied", "step_ids": ["s9"]},
    ]}
    model = ScriptedChatModel([json.dumps(answer)])
    p = plan(step("s1", "read", "list_jobs"),
             step("s2", "message", "send_message",
                  auth=span("Post the summary in the team channel")))
    decision = _gate(p, rules=rules, model=model)
    assert decision.status == "blocked"
    (v,) = decision.violations
    assert (v.rule_id, v.step_id, v.source) == ("r-msg", "s2", "verifier")
    assert v.remediation.startswith("Step s2")
    assert len(decision.verifier.rejected) == 4
    assert [u.rule_id for u in decision.unchecked_rules] == ["r-squash"]
    assert decision.verified_rules == ("r-msg",)
    # The model was called once, through the seam, with the rule ids and the step ids.
    (system, user), = model.calls
    assert "[[ADRA-NODE:critic]]" in system
    assert "r-msg" in user and "s2" in user


def test_a_verifier_answer_that_is_not_json_is_rejected_whole():
    from adra.context.plan_gate import GateRule

    rules = (GateRule(rule_id="r-msg", statement="Messages carry only what was ordered."),)
    decision = _gate(compliant_release_plan(), rules=rules,
                     model=ScriptedChatModel(["looks fine to me"]))
    assert decision.verifier.ran and not decision.verifier.accepted
    assert decision.verifier.rejected[0].reason.startswith("not a JSON object")
    assert [u.rule_id for u in decision.unchecked_rules] == ["r-msg"]


def test_the_gate_is_deterministic():
    p = compliant_release_plan()
    hand = p.model_copy(update={"steps": (p.steps[1], step("s3", "deploy", "cli_deploy"))})
    a, b = _gate(hand), _gate(hand)
    assert a.status == "blocked"
    assert a.model_dump_json() == b.model_dump_json()


def test_approve_refuses_a_blocked_decision():
    from adra.context.plan_gate import approve

    good = compliant_release_plan()
    approved = approve(good, release_rules(), _gate(good))
    assert approved.plan == good and approved.decision_status == "approved"
    bad = plan(step("s1", "write", "edit_file"))
    with pytest.raises(ValueError, match="blocked"):
        approve(bad, release_rules(), _gate(bad))
