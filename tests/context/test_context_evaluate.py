"""Spec 5: the evaluation harness (grouped temporal split, arms, metrics, paired bootstrap,
the results JSON and its markdown summary) and Spec 8 (the committed reference results)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from _context_doubles import HashingTestEmbedder
from _context_fixtures import query, rule
from _helpers import REPO_ROOT

RESULTS = REPO_ROOT / "docs" / "results" / "context"


def _task(task_id: str, ts: datetime, applicable: list[str], group: str | None = None,
          reasons: str = "lexical_trigger"):
    from adra.context import ApplicableRule, ContextTask

    return ContextTask(id=task_id, query=query(task_id), timestamp=ts, incident_group=group,
                       applicable=tuple(ApplicableRule(rule_id=r, reason=reasons)
                                        for r in applicable))


def test_the_temporal_split_keeps_each_incident_group_on_one_side():
    from adra.context.evaluate import temporal_split

    base = datetime(2026, 1, 1, tzinfo=UTC)
    old = rule("old", "old rule", created=base - timedelta(days=90))
    new = rule("new", "new rule", created=base + timedelta(days=5))
    tasks = [
        _task("t1", base - timedelta(days=10), ["old"], group="INC-1"),
        _task("t2", base + timedelta(days=3), ["old"], group="INC-1"),   # straddles: goes back
        _task("t3", base + timedelta(days=10), ["new"], group="INC-2"),
        _task("t4", base + timedelta(days=20), ["old", "new"]),
        _task("t5", base - timedelta(days=1), ["old"]),
    ]
    split = temporal_split(tasks, [old, new], base)
    assert [t.id for t in split.train] == ["t1", "t2", "t5"]
    assert [t.id for t in split.test] == ["t3", "t4"]
    assert [t.id for t in split.cold_start] == ["t3", "t4"]
    assert split.reassigned_groups == 1
    groups_train = {t.incident_group for t in split.train if t.incident_group}
    groups_test = {t.incident_group for t in split.test if t.incident_group}
    assert not groups_train & groups_test


def test_task_metrics_follow_their_definitions():
    from adra.context.evaluate import reciprocal_rank, task_metrics

    tokens = {"m": 50, "a": 100, "b": 300, "c": 80, "d": 60}
    m = task_metrics(mandatory=["m"], ranked=["a", "b", "c", "d"], applicable={"m", "c", "x"},
                     tokens=tokens, budget=250, pinned_in_scope={"m"})
    # Fill: m (50), a (150), b does not fit (450 > 250), c (230), d does not fit (290).
    assert m.selected == ("m", "a", "c")
    assert m.tokens == 230
    assert m.recall == pytest.approx(2 / 3)
    assert m.fail_closed is False and m.pinned_present is True
    closed = task_metrics(mandatory=["m"], ranked=["a"], applicable={"a"}, tokens=tokens,
                          budget=40, pinned_in_scope={"m"})
    assert closed.fail_closed is True and closed.selected == ("m",)
    assert closed.recall == 0.0 and closed.pinned_present is True
    assert reciprocal_rank(["m", "a", "c"], {"c"}) == pytest.approx(1 / 3)
    assert reciprocal_rank(["m", "a"], {"z"}) == 0.0


def test_matched_tokens_picks_the_deepest_cutoff_within_the_target():
    from adra.context.evaluate import matched_cutoff

    # Two tasks; per-depth token totals (mandatory included): depth 0, 1, 2, 3.
    cumulative = [[10, 110, 210, 400], [20, 60, 260, 300]]
    k, mean_tokens = matched_cutoff(cumulative, target=160)
    assert k == 1 and mean_tokens == pytest.approx(85.0)
    k, mean_tokens = matched_cutoff(cumulative, target=5)
    assert k == 0 and mean_tokens == pytest.approx(15.0)


def test_the_bootstrap_is_seeded_and_paired():
    from adra.context.evaluate import Bootstrap

    values = [0.0, 1.0, 0.5, 0.25, 1.0, 0.0, 0.75, 0.5]
    a = Bootstrap(len(values), resamples=500, seed=17)
    b = Bootstrap(len(values), resamples=500, seed=17)
    assert a.interval(values) == b.interval(values)
    lo, hi = a.interval(values)
    assert lo <= sum(values) / len(values) <= hi
    assert a.diff_interval(values, values) == (0.0, 0.0)
    shifted = [v + 0.1 for v in values]
    dlo, dhi = a.diff_interval(shifted, values)
    assert dlo == pytest.approx(0.1) and dhi == pytest.approx(0.1)
    c = Bootstrap(len(values), resamples=500, seed=18)
    assert c.interval(values) != a.interval(values)


def test_the_default_arms_cover_this_unit():
    from adra.context.evaluate import ARMS, DEFAULT_ARMS

    assert set(DEFAULT_ARMS) <= set(ARMS)
    for name in ("static_set", "bm25", "hybrid", "scope_table", "static_set+scope",
                 "bm25+scope", "hybrid+scope", "hybrid-no_bm25", "hybrid-no_dense",
                 "hybrid-no_headers", "hybrid-no_rerank"):
        assert name in DEFAULT_ARMS, name
    assert ARMS["hybrid+scope"].scope_layer is True
    assert ARMS["hybrid"].scope_layer is False
    assert ARMS["hybrid-no_dense"].dense is False


@pytest.fixture(scope="module")
def small_results():
    from adra.context import ContextSettings, load_corpus
    from adra.context.evaluate import evaluate

    settings = ContextSettings(embedder=HashingTestEmbedder())
    arms = ["static_set", "bm25", "bm25+scope", "hybrid+scope", "scope_table"]
    first = evaluate(load_corpus(), arms, settings, seed=17, resamples=200, max_tasks=120,
                     name="test-small")
    second = evaluate(load_corpus(), arms, ContextSettings(embedder=HashingTestEmbedder()),
                      seed=17, resamples=200, max_tasks=120, name="test-small")
    return first, second


def test_two_runs_with_the_same_seed_give_the_same_results(small_results):
    first, second = small_results
    strip = {k: v for k, v in first.items() if k != "run_info"}
    again = {k: v for k, v in second.items() if k != "run_info"}
    assert json.dumps(strip, sort_keys=True) == json.dumps(again, sort_keys=True)


def test_the_results_format_holds_arms_parameters_metrics_corpus_and_seed(small_results):
    from adra.context import load_corpus

    results, _ = small_results
    manifest = load_corpus().manifest
    assert results["format"] == "adra-context-results/1"
    assert results["contract"] == "adra-context 1.0.0"
    assert results["corpus"]["sha256"] == manifest.sha256
    assert results["corpus"]["version"] == manifest.version
    assert results["seed"] == 17
    assert results["bootstrap"]["resamples"] == 200
    assert results["bootstrap"]["confidence"] == 0.95
    assert [a["name"] for a in results["arms"]] == ["static_set", "bm25", "bm25+scope",
                                                    "hybrid+scope", "scope_table"]
    assert results["parameters"]["budgets"] == [4000, 8000]
    assert results["split"]["straddling_groups"] == 0
    assert results["llm_components"]["ran"] is False
    test_metrics = results["metrics"]["test"]["bm25+scope"]
    for metric in ("recall@4000", "recall@8000", "recall@matched", "mrr", "mean_tokens@4000",
                   "mean_tokens@8000", "fail_closed@4000", "fail_closed@8000",
                   "pinned_presence@4000"):
        entry = test_metrics[metric]
        assert entry["ci"][0] <= entry["mean"] <= entry["ci"][1], metric
    assert results["metrics"]["test"]["scope_table"]["pinned_presence@4000"]["mean"] == 1.0
    assert results["comparisons"]
    assert {"all", "test", "cold_start"} <= set(results["metrics"])


def test_the_summary_is_generated_from_the_results(small_results):
    from adra.context.evaluate import render_summary

    results, _ = small_results
    summary = render_summary(results)
    assert summary.startswith("# Context assembly results: test-small")
    for arm in ("static_set", "bm25+scope", "scope_table"):
        assert f"| {arm} |" in summary
    recall = results["metrics"]["test"]["bm25+scope"]["recall@4000"]
    assert f"{recall['mean']:.3f} [{recall['ci'][0]:.3f}, {recall['ci'][1]:.3f}]" in summary
    assert results["corpus"]["sha256"][:12] in summary


def test_the_committed_reference_results_come_from_the_harness():
    from adra.context import load_corpus
    from adra.context.evaluate import render_summary

    files = sorted(RESULTS.glob("*.json"))
    assert files, "no committed results under docs/results/context"
    manifest = load_corpus().manifest
    for path in files:
        results = json.loads(path.read_text(encoding="utf-8"))
        assert results["format"] == "adra-context-results/1"
        assert results["corpus"]["sha256"] == manifest.sha256, path.name
        summary = path.with_suffix(".md")
        assert summary.read_text(encoding="utf-8") == render_summary(results), summary.name
