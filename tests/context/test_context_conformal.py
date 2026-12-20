"""Spec 1: scope-gated conformal rule selection: calibration on a split, the conformal risk
control threshold with its finite-sample correction, ties, small calibration sets, recency
weighting and windows, the empty-set convention, the calibration and test sides kept apart,
held-out risk against alpha, and the use through ``select``."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest
from _context_doubles import HashingTestEmbedder

T0 = datetime(2025, 6, 1, tzinfo=UTC)


def _ct(task_id, scores, n_applicable=None, mandatory_hits=0, ts=T0, group=None):
    from adra.context.conformal import CalibrationTask

    return CalibrationTask(task_id=task_id, timestamp=ts, incident_group=group,
                           scores=tuple(scores),
                           n_applicable=len(scores) + mandatory_hits
                           if n_applicable is None else n_applicable,
                           mandatory_hits=mandatory_hits)


def test_the_loss_is_the_missed_fraction_and_monotone():
    from adra.context.conformal import task_loss

    task = _ct("t", [0.9, 0.5, None], mandatory_hits=1)  # 4 applicable, one in M
    assert task_loss(task, 0.95) == pytest.approx(3 / 4)
    assert task_loss(task, 0.9) == pytest.approx(2 / 4)
    assert task_loss(task, 0.5) == pytest.approx(1 / 4)
    assert task_loss(task, None) == 0.0                   # the full set holds every unit
    previous = 1.0
    for threshold in (1.0, 0.9, 0.7, 0.5, 0.1, None):
        loss = task_loss(task, threshold)
        assert loss <= previous
        previous = loss


def test_an_empty_applicable_set_has_loss_zero_and_counts_in_n():
    from adra.context.conformal import Calibration, crc_threshold, task_loss

    empty = _ct("e", [], n_applicable=0)
    assert task_loss(empty, 0.99) == 0.0
    cal = Calibration(tasks=(empty, *(_ct(f"t{i}", [0.5]) for i in range(19))), base="bm25",
                      score="bm25_score", source="test")
    assert crc_threshold(cal, 0.1).n == 20


def test_the_threshold_is_the_largest_score_whose_corrected_risk_is_within_alpha():
    from adra.context.conformal import Calibration, crc_threshold

    # n = 3, B = 1, alpha = 0.5: (3/4) R + 1/4 <= 1/2 holds for R <= 1/3.
    cal = Calibration(tasks=(_ct("a", [0.9, 0.5]), _ct("b", [0.8]), _ct("c", [0.3, 0.2])),
                      base="bm25", score="bm25_score", source="test")
    th = crc_threshold(cal, 0.5)
    # Risks: 0.9 -> 5/6, 0.8 -> 1/2, 0.5 -> 1/3 (the largest feasible), 0.3 -> 1/6.
    assert th.lambda_hat == 0.5
    assert th.kind == "calibrated"
    assert th.corrected_risk == pytest.approx(0.5)
    assert th.empirical_risk == pytest.approx(1 / 3)


def test_a_calibration_too_small_for_alpha_gives_the_full_set_or_a_refusal():
    from adra.context.conformal import Calibration, CalibrationTooSmall, crc_threshold

    cal = Calibration(tasks=tuple(_ct(f"t{i}", [0.5]) for i in range(5)), base="bm25",
                      score="bm25_score", source="test")
    th = crc_threshold(cal, 0.1)            # B/(n+1) = 1/6 > 0.1: vacuous
    assert th.lambda_hat is None and th.kind == "full_set_small_calibration"
    assert th.minimum_n == 9
    with pytest.raises(CalibrationTooSmall, match="at least 9"):
        crc_threshold(cal, 0.1, on_small="refuse")


def test_ties_at_the_threshold_are_all_in_the_set():
    from adra.context.conformal import conformal_members

    members = conformal_members([("b", 0.5), ("a", 0.5), ("c", 0.7), ("d", 0.2)], 0.5)
    assert members == ["c", "a", "b"]       # score descending, then rule id
    assert conformal_members([("b", 0.5), ("d", None)], None) == ["b", "d"]


def test_recency_and_window_weights():
    from adra.context.conformal import (
        Calibration,
        crc_threshold,
        recency_weights,
        window_weights,
    )

    tasks = (_ct("old", [0.9], ts=T0 - timedelta(days=180)),
             _ct("mid", [0.9], ts=T0 - timedelta(days=90)),
             _ct("new", [0.9], ts=T0))
    cal = Calibration(tasks=tasks, base="bm25", score="bm25_score", source="test")
    w = recency_weights(cal, T0, half_life_days=90)
    assert w == pytest.approx([0.25, 0.5, 1.0])
    assert window_weights(cal, T0, window_days=100) == [0.0, 1.0, 1.0]
    many = Calibration(tasks=tuple(_ct(f"t{i}", [0.1 * (i % 10) + 0.05],
                                       ts=T0 - timedelta(days=i)) for i in range(60)),
                       base="bm25", score="bm25_score", source="test")
    plain = crc_threshold(many, 0.2)
    recent = crc_threshold(many, 0.2, weights=recency_weights(many, T0, 30.0),
                           weighting="recency")
    assert recent.weighting == "recency" and plain.weighting == "none"
    assert recent.n_effective < plain.n_effective == pytest.approx(60.0)


def test_held_out_risk_stays_within_alpha_over_seeds():
    """Exchangeable synthetic tasks: the mean held-out loss over seeds is at most alpha plus
    the binomial 95 % half-width (Theorem 1). The method claims no lower bound (the loss
    jumps); the second assertion only checks that the threshold is not needlessly loose on
    these continuous scores (at least alpha - 2B/(n+1) minus the half-width)."""
    from adra.context.conformal import Calibration, crc_threshold, task_loss

    alpha, n, m, seeds = 0.1, 400, 1000, 30
    losses: list[float] = []
    for seed in range(seeds):
        rng = random.Random(seed)

        def draw(prefix, count, rng=rng):
            out = []
            for i in range(count):
                k = rng.randint(1, 5)
                out.append(_ct(f"{prefix}{i}", [rng.betavariate(2, 1) * rng.random()
                                                for _ in range(k)]))
            return out

        cal = Calibration(tasks=tuple(draw("c", n)), base="bm25", score="bm25_score",
                          source="test")
        th = crc_threshold(cal, alpha)
        losses += [task_loss(t, th.lambda_hat) for t in draw("t", m)]
    mean = sum(losses) / len(losses)
    half = 1.96 * math.sqrt(alpha * (1 - alpha) / len(losses))
    assert mean <= alpha + half, mean
    assert mean >= alpha - 2 / (n + 1) - half, mean


def test_calibration_and_test_sides_never_share_a_task_or_an_incident():
    from adra.context.conformal import Calibration

    cal = Calibration(tasks=(_ct("t1", [0.5], group="INC-1"), _ct("t2", [0.5])), base="bm25",
                      score="bm25_score", source="test")
    cal.check_disjoint(["t3"], ["INC-2"])
    with pytest.raises(ValueError, match="test task"):
        cal.check_disjoint(["t2"], [])
    with pytest.raises(ValueError, match="incident"):
        cal.check_disjoint(["t9"], ["INC-1"])


@pytest.fixture(scope="module")
def corpus():
    from adra.context import load_corpus

    return load_corpus()


@pytest.fixture(scope="module")
def small_calibration(corpus):
    from adra.context import ContextSettings, MethodSpec
    from adra.context.conformal import calibrate

    settings = ContextSettings(embedder=HashingTestEmbedder())
    spec = MethodSpec(name="conformal", depth=400)
    cutoff = corpus.manifest.split_cutoff
    early = [t for t in corpus.tasks if t.timestamp < cutoff][:40]
    return calibrate(corpus, spec, settings, tasks=early), settings, spec


def test_select_with_the_conformal_method_records_its_parameters(corpus, small_calibration):
    from adra.context import ContextQuery, select
    from adra.context.scope import decide

    calibration, settings, spec = small_calibration
    query = ContextQuery(task="Backfill payments for the last six months on prod.",
                         workspace="platform", repository="ingest-payments",
                         task_type="data_fix", environment="prod",
                         action_classes=("read", "write", "deploy"), budget_tokens=8000)
    selection = select(query, corpus, spec, settings, calibration=calibration)
    record = selection.conformal
    assert selection.contract == "adra-context 1.1.0"
    assert record is not None and record.alpha == 0.1 and record.n == 40
    assert record.base == "hybrid" and record.score == "fused_rrf_score"
    assert record.weighting == "none" and record.loss_bound == 1.0
    assert selection.method.name == "conformal"
    pinned = {r.id for r in decide(query, corpus.rules).mandatory}
    assert pinned <= {u.rule_id for u in selection.selected}
    assert selection.preflight is not None
    again = select(query, corpus, spec, settings, calibration=calibration)
    assert again.model_dump_json() == selection.model_dump_json()
    if record.lambda_hat is not None:
        for unit in selection.selected:
            if not unit.mandatory:
                assert "lambda-hat" in unit.reason


def test_select_conformal_works_on_the_bm25_scorer(corpus):
    from adra.context import ContextQuery, ContextSettings, MethodSpec, select
    from adra.context.conformal import calibrate
    from adra.context.models import ConformalParams

    spec = MethodSpec(name="conformal", conformal=ConformalParams(base="bm25", alpha=0.2))
    settings = ContextSettings()
    early = [t for t in corpus.tasks if t.timestamp < corpus.manifest.split_cutoff][:30]
    calibration = calibrate(corpus, spec, settings, tasks=early)
    selection = select(ContextQuery(task="review the backfill job", budget_tokens=6000),
                       corpus, spec, settings, calibration=calibration)
    assert selection.conformal.base == "bm25" and selection.conformal.score == "bm25_score"


def test_conformal_selection_needs_calibration_tasks():
    from _context_fixtures import small_rules

    from adra.context import ContextQuery, ContextSettings, MethodSpec, select

    with pytest.raises(ValueError, match="calibration"):
        select(ContextQuery(task="x", budget_tokens=100), small_rules(),
               MethodSpec(name="conformal", conformal={"base": "bm25"}), ContextSettings())
