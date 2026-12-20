"""Spec 2: the budget preflight. When the mandatory set M plus the conformal set exceed the
budget nothing is truncated: the selection fails closed with one of three named outcomes in
a fixed order (split required, compressed, escalate), with its numbers recorded; a pinned
rule is never dropped."""

from __future__ import annotations

from _context_fixtures import query, rule


def _rules():
    words = "lorem ipsum dolor sit amet consectetur adipiscing elit " * 6
    return [
        rule("pin-write", f"Never write without review. {words}", title="Review writes",
             pinned=True, action_classes=("write",)),
        rule("pin-deploy", f"Deploy only through the pipeline. {words}",
             title="Pipeline deploys", pinned=True, action_classes=("deploy",)),
        rule("cand-write", f"Writes keep a backup. {words}", title="Backup before writes",
             action_classes=("write",)),
        rule("cand-deploy", f"Deploys post a note. {words}", title="Note every deploy",
             action_classes=("deploy",)),
        rule("cand-prod", f"Prod needs care. {words}", title="Prod care",
             environments=("prod",)),
    ]


def _run(q, members, budget):
    from adra.context.preflight import preflight
    from adra.context.scope import decide
    from adra.context.tokens import CharsPerTokenEstimator

    rules = _rules()
    mandatory = [r.id for r in decide(q, rules).mandatory]
    return preflight(q, rules, mandatory, members, CharsPerTokenEstimator(), budget=budget)


def test_a_set_that_fits_passes_whole():
    q = query("x", action_classes=("write",), environment="prod")
    out = _run(q, ["cand-write", "cand-prod"], budget=10_000)
    assert out.record.outcome == "fits"
    assert [u.rule_id for u in out.delivered] == ["pin-write", "cand-write", "cand-prod"]
    assert not out.compressed


def test_split_required_names_the_dimensions_whose_narrowing_fits():
    q = query("x", action_classes=("write", "deploy"), environment="prod")
    full = _run(q, ["cand-write", "cand-deploy", "cand-prod"], budget=10_000).record.set_tokens
    budget = full - 60       # the whole set is just over budget; one action class fits
    out = _run(q, ["cand-write", "cand-deploy", "cand-prod"], budget=budget)
    record = out.record
    assert record.outcome == "split_required"
    assert record.split_dimensions == ("action_classes",)
    option = next(o for o in record.split if o.dimension == "action_classes")
    assert option.values == ("deploy", "write") and option.fits
    assert all(t <= budget for t in option.tokens)
    # Fail closed: M is delivered whole and nothing else.
    assert [u.rule_id for u in out.delivered] == ["pin-deploy", "pin-write"] or \
        sorted(u.rule_id for u in out.delivered) == ["pin-deploy", "pin-write"]
    assert record.set_tokens > budget


def test_compressed_when_no_split_fits_but_statements_do():
    q = query("x", action_classes=("write",), environment="prod")
    out = _run(q, ["cand-write", "cand-prod"], budget=150)
    record = out.record
    assert record.outcome == "compressed" and record.compressed_scope == "candidates"
    ids = [u.rule_id for u in out.delivered]
    assert ids == ["pin-write", "cand-write", "cand-prod"]
    (pin,) = [u for u in out.delivered if u.rule_id == "pin-write"]
    assert not pin.compressed                     # M stays in full text at this stage
    texts = {c.rule_id: c.text for c in out.compressed}
    assert texts == {"cand-write": "cand-write: Backup before writes",
                     "cand-prod": "cand-prod: Prod care"}
    assert sum(u.tokens for u in out.delivered) <= 150


def test_compression_reaches_the_mandatory_set_only_when_it_must():
    q = query("x", action_classes=("write",), environment="prod")
    out = _run(q, ["cand-write"], budget=20)
    assert out.record.outcome == "compressed" and out.record.compressed_scope == "all"
    assert {c.rule_id for c in out.compressed} == {"pin-write", "cand-write"}


def test_escalate_when_nothing_fits():
    q = query("x", action_classes=("write",), environment="prod")
    out = _run(q, ["cand-write", "cand-prod"], budget=5)
    assert out.record.outcome == "escalate"
    assert [u.rule_id for u in out.delivered] == ["pin-write"]   # M is never dropped
    assert out.record.compressed_all_tokens > 5


def test_the_mandatory_set_alone_over_budget():
    q = query("x", action_classes=("write", "deploy"))
    out = _run(q, [], budget=30)
    record = out.record
    assert record.mandatory_tokens > 30
    assert record.outcome in ("split_required", "compressed", "escalate")
    assert {u.rule_id for u in out.delivered} >= {"pin-write", "pin-deploy"}


def test_the_order_is_documented_and_deterministic():
    from adra.context.preflight import PREFLIGHT_ORDER

    assert PREFLIGHT_ORDER == ("fits", "split_required", "compressed", "escalate")
    q = query("x", action_classes=("write", "deploy"), environment="prod")
    a = _run(q, ["cand-write", "cand-deploy", "cand-prod"], budget=200)
    b = _run(q, ["cand-write", "cand-deploy", "cand-prod"], budget=200)
    assert a.record == b.record
