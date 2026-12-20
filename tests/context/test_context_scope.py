"""Spec 3: the scope decision table with pinned rules (collect hit policy over five scope
dimensions; completeness, pinned presence and fail-closed)."""

from __future__ import annotations

import itertools

import pytest
from _context_doubles import HashingTestEmbedder
from _context_fixtures import query, rule, small_rules


def _decide(rules, q):
    from adra.context.scope import decide

    return decide(q, rules)


def test_an_empty_dimension_means_any():
    from adra.context.scope import match

    free = rule("free", "applies anywhere")
    for q in (query(), query(environment="prod", repository="x", task_type="deploy",
                           workspace="w", action_classes=("deploy",))):
        assert match(free, q).status == "holds"


def test_collect_returns_every_row_that_holds():
    rules = small_rules()
    q = query("review", repository="ingest-pipelines", task_type="code_review",
              environment="prod", action_classes=("read", "deploy"))
    decision = _decide(rules, q)
    held = {r.id for r in decision.holds}
    assert {"secret-never-committed", "prod-deploy-via-pipeline", "ingest-tests-layout",
            "backfill-unpause-after", "timezone-utc"} <= held
    assert "warehouse-grain-test" in {r.id for r in decision.fails}
    assert [r.id for r in decision.mandatory] == ["prod-deploy-via-pipeline",
                                                  "secret-never-committed"]


def test_unknown_query_dimensions_admit_only_unscoped_pinned_rules():
    decision = _decide(small_rules(), query("anything"))
    assert [r.id for r in decision.mandatory] == ["secret-never-committed"]
    unknown = {r.id for r in decision.unknown}
    assert {"prod-deploy-via-pipeline", "ingest-tests-layout", "warehouse-grain-test"} == unknown
    assert not decision.fails


def test_a_contradicted_dimension_fails():
    from adra.context.scope import match

    prod = rule("p", "prod only", environments=("prod",))
    result = match(prod, query(environment="dev"))
    assert result.status == "fails"
    assert result.failed == ("environments",)


def test_action_classes_intersect():
    from adra.context.scope import match

    promote = rule("p", "promote rule", action_classes=("promote",))
    assert match(promote, query(action_classes=("read", "promote"))).status == "holds"
    assert match(promote, query(action_classes=("read",))).status == "fails"
    assert match(promote, query()).status == "unknown"


def test_repository_globs_match_by_fnmatch():
    from adra.context.scope import match

    ingest = rule("i", "ingest", repositories=("ingest-*",))
    assert match(ingest, query(repository="ingest-pipelines")).status == "holds"
    assert match(ingest, query(repository="warehouse-models")).status == "fails"


def test_the_table_is_complete():
    """Every query, scope fields known or not, gets an answer, and every rule lands in
    exactly one of holds, unknown or fails."""
    rules = small_rules()
    values = {
        "workspace": (None, "platform"),
        "repository": (None, "ingest-pipelines", "warehouse-models"),
        "task_type": (None, "code_review", "deploy"),
        "environment": (None, "dev", "prod"),
        "action_classes": ((), ("deploy",), ("read", "comment")),
    }
    names = list(values)
    for combo in itertools.product(*values.values()):
        q = query("t", **dict(zip(names, combo, strict=True)))
        decision = _decide(rules, q)
        ids = [r.id for r in (*decision.holds, *decision.unknown, *decision.fails)]
        assert sorted(ids) == sorted(r.id for r in rules)
        assert all(r.pinned for r in decision.mandatory)
        assert {r.id for r in decision.mandatory} <= {r.id for r in decision.holds}
        held_pinned = {r.id for r in decision.holds if r.pinned}
        assert held_pinned == {r.id for r in decision.mandatory}


def _settings():
    from adra.context import ContextSettings

    return ContextSettings(embedder=HashingTestEmbedder())


@pytest.mark.parametrize("method", ["scope_table", "static_set", "bm25", "hybrid"])
def test_every_pinned_rule_in_scope_is_selected_at_any_budget(method):
    from adra.context import MethodSpec, select
    from adra.context.tokens import CharsPerTokenEstimator, render_unit

    rules = small_rules()
    estimator = CharsPerTokenEstimator()
    pinned_tokens = sum(estimator.count(render_unit(r)) for r in rules if r.pinned)
    for budget in (pinned_tokens, pinned_tokens + 7, pinned_tokens + 40, 4000):
        q = query("ship the release to prod", budget=budget, environment="prod",
                  action_classes=("deploy",))
        spec = MethodSpec(name=method, scope_layer=True)
        selection = select(q, rules, spec, _settings())
        chosen = {s.rule_id for s in selection.selected}
        assert {"secret-never-committed", "prod-deploy-via-pipeline"} <= chosen
        assert selection.status == "selected"
        assert selection.total_tokens <= budget
        assert not any(d.rule_id in {"secret-never-committed", "prod-deploy-via-pipeline"}
                       for d in selection.dropped)


def test_the_selection_fails_closed_when_the_mandatory_set_exceeds_the_budget():
    from adra.context import select

    q = query("ship the release to prod", budget=10, environment="prod",
              action_classes=("deploy",))
    selection = select(q, small_rules(), "scope_table", _settings())
    assert selection.status == "fail_closed"
    assert {s.rule_id for s in selection.selected} == {"secret-never-committed",
                                                       "prod-deploy-via-pipeline"}
    assert all(s.mandatory for s in selection.selected)
    assert selection.mandatory_tokens > selection.budget_tokens
    assert "exceeds the budget" in selection.reason
    assert not selection.dropped


def test_an_empty_corpus_gives_an_empty_selection():
    from adra.context import select

    selection = select(query("anything"), [], "hybrid", _settings())
    assert selection.status == "selected"
    assert selection.selected == () and selection.mandatory == ()


def test_an_empty_corpus_plus_a_pinned_rule_gives_m():
    from adra.context import select

    only = [rule("g", "global pinned rule", pinned=True)]
    selection = select(query("anything"), only, "hybrid", _settings())
    assert [s.rule_id for s in selection.selected] == ["g"]
    assert [m.rule_id for m in selection.mandatory] == ["g"]


def test_scope_table_alone_orders_by_specificity_then_id():
    from adra.context import select

    rules = small_rules()
    q = query("review", repository="ingest-pipelines", task_type="code_review")
    selection = select(q, rules, "scope_table", _settings())
    assert [s.rule_id for s in selection.selected] == ["secret-never-committed",
                                                       "ingest-tests-layout"]
    assert selection.method.name == "scope_table"


def test_the_scope_layer_removes_rules_whose_scope_fails():
    from adra.context import MethodSpec, select

    rules = small_rules()
    q = query("warehouse grain test review", repository="ingest-pipelines")
    bare = select(q, rules, MethodSpec(name="bm25", scope_layer=False), _settings())
    gated = select(q, rules, MethodSpec(name="bm25", scope_layer=True), _settings())
    assert "warehouse-grain-test" in {c.rule_id for c in bare.candidates}
    assert "warehouse-grain-test" not in {c.rule_id for c in gated.candidates}
    assert bare.mandatory == ()
