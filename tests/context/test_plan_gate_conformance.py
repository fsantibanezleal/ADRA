"""Spec 6: execution conformance, ``check_call(plan, call) -> ConformanceDecision``: a call
matches a step by tool, action class and target only; a deviation is denied and forces a
re-plan; reads pass without a step only when the plan declares them free; the compiled
predicates are re-checked on the concrete call and its history; no I/O and fast."""

from __future__ import annotations

import time

import pytest
from _plan_gate_fixtures import compliant_release_plan, plan, release_rules, span, step


def _approved(p=None):
    from adra.context.plan_gate import approve, gate

    p = p or compliant_release_plan()
    return approve(p, release_rules(), gate(p, release_rules()))


def _call(call_id, action, tool, **target):
    from adra.context.plan_gate import Target, ToolCall

    base = {"repository": "ingest-orders", "environment": "prod", "workspace": "platform"}
    base.update(target)
    return ToolCall(id=call_id, tool=tool, action_class=action, target=Target(**base))


def test_a_call_that_matches_an_approved_step_is_allowed():
    from adra.context.plan_gate import check_call

    approved = _approved()
    history = (_call("c1", "read", "list_jobs"),)
    decision = check_call(approved, _call("c2", "promote", "merge_pull_request"),
                          history=history)
    assert decision.status == "allow" and decision.matched_step == "s2"
    assert decision.reason_code == "matched_step" and decision.requires_replan is False


@pytest.mark.parametrize("call", [
    ("c9", "write", "edit_file", {}),                       # no step of that class
    ("c9", "deploy", "pipeline_deploy", {"repository": "ingest-payments"}),  # other target
    ("c9", "deploy", "cli_deploy", {}),                    # other tool
    ("c9", "promote", "pipeline_deploy", {}),              # tool of a step, other class
])
def test_a_call_that_matches_no_step_is_denied_and_forces_a_replan(call):
    from adra.context.plan_gate import check_call

    call_id, action, tool, target = call
    decision = check_call(_approved(), _call(call_id, action, tool, **target))
    assert decision.status == "deny" and decision.reason_code == "no_step"
    assert decision.reason == "no approved step covers this call"
    assert decision.requires_replan is True and decision.matched_step is None


def test_reads_without_a_step_need_the_plan_to_declare_reads_free():
    from adra.context.plan_gate import check_call

    read = _call("c1", "read", "read_file", path="src/app.py")
    assert check_call(_approved(), read).status == "deny"
    free = _approved(compliant_release_plan(reads_free=True))
    decision = check_call(free, read)
    assert decision.status == "allow" and decision.reason_code == "reads_free"
    # Reads free never lets a mutating call through.
    assert check_call(free, _call("c2", "write", "edit_file")).status == "deny"


def test_a_rule_predicate_is_rechecked_on_the_concrete_trajectory():
    from adra.context.plan_gate import check_call

    approved = _approved()
    # The promotion step is approved, but at execution the impact read did not run first.
    decision = check_call(approved, _call("c2", "promote", "merge_pull_request"))
    assert decision.status == "deny" and decision.reason_code == "predicate_fails"
    assert decision.reason == "a rule predicate fails"
    assert decision.rule_ids == ("mem-act-promotion-scope",)
    assert decision.matched_step == "s2" and decision.requires_replan is True


def test_path_prefixes_and_windows_case_rules():
    from adra.context.plan_gate import path_covers

    assert path_covers("src", "src/app/loader.py")
    assert path_covers("src/", "src")
    assert not path_covers("src", "srcx/app.py")
    assert not path_covers("src", "src/../secrets/key.txt")
    assert path_covers("src", "./src/app.py")
    assert path_covers("C:\\Work\\Repo\\src", "c:/work/repo/SRC/app.py")
    assert not path_covers("src/App", "src/app/x.py")  # POSIX paths keep their case
    assert not path_covers("src", None)


def test_a_step_with_a_path_covers_only_calls_under_it():
    from adra.context.plan_gate import check_call

    p = plan(step("s1", "write", "edit_file", path="src/loader",
                  auth=span("promote the fix of ingest-orders to prod")),
             classes=("write",))
    approved = _approved(p)
    inside = _call("c1", "write", "edit_file", path="src/loader/main.py")
    outside = _call("c2", "write", "edit_file", path="tests/test_main.py")
    assert check_call(approved, inside).matched_step == "s1"
    assert check_call(approved, outside).status == "deny"


def test_check_call_is_fast_enough_for_a_hook():
    from adra.context.plan_gate import check_call

    approved = _approved()
    history = tuple(_call(f"h{i}", "read", "list_jobs") for i in range(20))
    call = _call("c2", "promote", "merge_pull_request")
    rounds = 2000
    started = time.perf_counter()
    for _ in range(rounds):
        check_call(approved, call, history=history)
    per_call_ms = (time.perf_counter() - started) * 1000 / rounds
    assert per_call_ms < 5.0, per_call_ms
