"""Experiments of the paper on scope-gated conformal rule selection.

Runs the published ``adra`` 0.8.0 (``pip install "adra[context]==0.8.0"``) on its bundled
synthetic corpus 1.1.0 and writes ``data/experiments.json`` next to this file. Every number
the paper computes anew comes from that file; every other number comes from the committed
harness results ``docs/results/context/synthetic-1.1.0.json``.

The protocol is the harness's (``adra.context.evaluate``): tasks sorted by time, the grouped
temporal split at the manifest's cutoff, each task answered over the rules as of its
timestamp, rankings kept to depth 400, paired percentile bootstrap with 2000 resamples and
seed 17. The library functions do the work (``rank``, ``score_pool``, ``calibration_task``,
``crc_threshold``, ``threshold_for``, ``conformal_members``, ``preflight``,
``temporal_split``, ``matched_cutoff``, ``Bootstrap``); this script only loops over them.

Usage (the embedding model must be in the cache folder; nothing is downloaded):

    python run_experiments.py --model-cache <folder> [--cache <folder>] [--no-harness]

``--cache`` keeps the rankings of every task (the slow part) between runs; the output does
not depend on it. ``--no-harness`` skips the reproduction of the harness's own run.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import statistics
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT = HERE / "data" / "experiments.json"
DEPTH = 400
RESAMPLES = 2000
SEED_BOOT = 17
SEED_SUB = 2026
BUDGETS = (1000, 2000, 3000, 4000, 6000, 8000)
ALPHA_GRID = tuple(round(0.02 + 0.01 * i, 2) for i in range(29)) + (0.35, 0.40, 0.50)
HARNESS_ALPHAS = (0.05, 0.10, 0.20)
CAL_SIZES = (5, 8, 9, 10, 15, 20, 30, 50, 75, 100, 150, 200, 300, 370)
CAL_DRAWS = 500
SPLIT_DRAWS = 200
CURVE_K = 160
BASES = ("hybrid+scope", "hybrid", "bm25+scope", "scope_table", "static_set+scope")


def r6(x: float | None) -> float | None:
    return None if x is None else round(float(x), 6)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model-cache", required=True, help="folder holding the embedding model")
    ap.add_argument("--cache", default=None, help="folder for the per-task rankings")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--no-harness", action="store_true")
    args = ap.parse_args(argv)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    started = time.perf_counter()

    from adra.context.conformal import (Calibration, Scored, calibration_task,
                                        conformal_members, crc_threshold, minimum_n,
                                        score_pool, task_loss, threshold_for)
    from adra.context.corpus import load_corpus
    from adra.context.evaluate import (Bootstrap, binomial_half_width, matched_cutoff,
                                       temporal_split)
    from adra.context.models import ConformalParams, MethodSpec
    from adra.context.preflight import preflight
    from adra.context.scope import decide
    from adra.context.selection import conformal_base, rank
    from adra.context.settings import ContextSettings
    from adra.context.tokens import render_unit

    version = metadata.version("adra")
    settings = ContextSettings(model_cache_dir=Path(args.model_cache))
    reranker, rerank_why = settings.reranker()
    corpus = load_corpus()
    tasks = sorted(corpus.tasks, key=lambda t: (t.timestamp, t.id))
    cutoff = corpus.manifest.split_cutoff
    split = temporal_split(tasks, corpus.rules, cutoff)
    estimator = settings.estimator

    def spec(base: str, scope: bool, alpha: float = 0.1, weighting: str = "none") -> MethodSpec:
        return MethodSpec(name="conformal", scope_layer=scope, depth=DEPTH,
                          conformal=ConformalParams(base=base, alpha=alpha,
                                                    weighting=weighting))

    base_specs = {"hybrid+scope": spec("hybrid", True), "hybrid": spec("hybrid", False),
                  "bm25+scope": spec("bm25", True), "scope_table": spec("scope_table", True),
                  "static_set+scope": spec("static_set", True)}

    # ---- Rankings of every task under every base (cached; the slow part). ----
    cache_file = Path(args.cache) / f"rankings-adra-{version}.json" if args.cache else None
    cached: dict[str, Any] = {}
    if cache_file is not None and cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
    rank_started = time.perf_counter()
    rules_of: dict[str, tuple] = {}
    tokens: dict[str, int] = {}
    for task in tasks:
        rules = corpus.rules_as_of(task.timestamp)
        rules_of[task.id] = rules
        for r in rules:
            if r.id not in tokens:
                tokens[r.id] = estimator.count(render_unit(r))
        if task.id in cached:
            continue
        entry: dict[str, Any] = {}
        for name, s in base_specs.items():
            ranking = rank(task.query, rules, conformal_base(s), settings)
            scored = score_pool(task.query, rules, s, settings, ranking=ranking)
            item = {"m": [r.id for r in scored.mandatory],
                    "pairs": [[rid, sc] for rid, sc in scored.pairs],
                    "ranked": [c.rule_id for c in ranking.candidates],
                    "score": scored.score}
            if name == "hybrid+scope":
                item["comp"] = {c.rule_id: [c.components.bm25_rank, c.components.dense_rank]
                                for c in ranking.candidates}
            entry[name] = item
        cached[task.id] = entry
    rank_seconds = time.perf_counter() - rank_started
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cached), encoding="utf-8")

    by_id = {t.id: t for t in tasks}
    rule_index = {r.id: r for r in corpus.rules}
    applicable = {t.id: {a.rule_id for a in t.applicable} for t in tasks}
    reasons = {t.id: {a.rule_id: a.reason for a in t.applicable} for t in tasks}
    pinned_in_scope = {t.id: {r.id for r in decide(t.query, rules_of[t.id]).mandatory}
                       for t in tasks}
    train_ids = [t.id for t in split.train]
    test_ids = [t.id for t in split.test]
    cold_ids = [t.id for t in split.cold_start]

    def scored_of(task_id: str, base: str) -> Scored:
        e = cached[task_id][base]
        return Scored(mandatory=tuple(rule_index[i] for i in e["m"]), mandatory_reasons={},
                      pairs=tuple((rid, sc) for rid, sc in e["pairs"]), candidates=(),
                      score=e["score"], method=None, rules={})  # type: ignore[arg-type]

    def calibration(base: str, ids: list[str], source: str = "train") -> Calibration:
        items = tuple(calibration_task(by_id[i], scored_of(i, base)) for i in ids)
        return Calibration(tasks=items, base=base_specs[base].conformal.base,
                           score=cached[ids[0]][base]["score"], source=source)

    boot_cache: dict[int, Any] = {}

    def boot(n: int):
        if n not in boot_cache:
            boot_cache[n] = Bootstrap(n, RESAMPLES, SEED_BOOT)
        return boot_cache[n]

    def entry(values: list[float]) -> dict[str, Any]:
        ci = boot(len(values)).interval(values) if values else None
        mean = math.fsum(values) / len(values) if values else None
        return {"mean": r6(mean), "ci": list(ci) if ci else None, "n": len(values)}

    def recall(chosen: set[str], app: set[str]) -> float:
        return 1.0 if not app else len(chosen & app) / len(app)

    # ---- Fast per-task tables for a base: recall and tokens at any threshold. ----
    class Fast:
        def __init__(self, base: str, ids: list[str]) -> None:
            self.rows = []
            for i in ids:
                e = cached[i][base]
                app = applicable[i]
                m = e["m"]
                m_hits = len(set(m) & app)
                m_tok = sum(tokens[r] for r in m)
                scored = sorted(((sc, rid) for rid, sc in e["pairs"] if sc is not None),
                                key=lambda p: (-p[0], p[1]))
                neg = [-sc for sc, _ in scored]
                cum_tok, cum_hit = [0], [0]
                for _, rid in scored:
                    cum_tok.append(cum_tok[-1] + tokens[rid])
                    cum_hit.append(cum_hit[-1] + (rid in app))
                unscored = [rid for rid, sc in e["pairs"] if sc is None]
                self.rows.append({
                    "n_app": len(app), "m_hits": m_hits, "m_tok": m_tok, "neg": neg,
                    "cum_tok": cum_tok, "cum_hit": cum_hit,
                    "full_tok": cum_tok[-1] + sum(tokens[r] for r in unscored),
                    "full_hit": cum_hit[-1] + sum(1 for r in unscored if r in app),
                    "units_m": len(m), "units_full": len(e["pairs"])})

        def at(self, lam: float | None) -> tuple[list[float], list[float], list[float]]:
            rec, tok, units = [], [], []
            for row in self.rows:
                if lam is None:
                    hits, t, u = row["full_hit"], row["full_tok"], row["units_full"]
                elif math.isinf(lam):
                    hits, t, u = 0, 0, 0
                else:
                    # members: scores >= lam, that is negated scores <= -lam
                    j = _count_le(row["neg"], -lam)
                    hits, t, u = row["cum_hit"][j], row["cum_tok"][j], j
                n = row["n_app"]
                rec.append(1.0 if not n else (row["m_hits"] + hits) / n)
                tok.append(float(row["m_tok"] + t))
                units.append(float(row["units_m"] + u))
            return rec, tok, units

    # ---- Fixed-depth records (the harness's cum_tokens and cum_hits). ----
    def fixed_records(base: str, ids: list[str]) -> list[tuple[list[int], list[int], int]]:
        out = []
        for i in ids:
            e = cached[i][base]
            app = applicable[i]
            m = e["m"]
            ct, ch = [sum(tokens[r] for r in m)], [len(set(m) & app)]
            for rid in e["ranked"]:
                ct.append(ct[-1] + tokens[rid])
                ch.append(ch[-1] + (rid in app))
            out.append((ct, ch, len(app)))
        return out

    def depth_recall(rec: tuple[list[int], list[int], int], k: int) -> float:
        ct, ch, n = rec
        return 1.0 if not n else ch[min(k, len(ch) - 1)] / n

    fixed = {b: fixed_records(b, test_ids) for b in ("hybrid", "hybrid+scope", "bm25+scope",
                                                       "scope_table")}

    def matched(rec_a: list[float], tok_a: list[float], other: str) -> dict[str, Any]:
        target = round(math.fsum(tok_a) / len(tok_a), 6)
        rows = fixed[other]
        k, mean_tokens = matched_cutoff([r[0] for r in rows], target)
        vb = [depth_recall(r, k) for r in rows]
        diff = [a - b for a, b in zip(rec_a, vb, strict=True)]
        ci = boot(len(diff)).interval(diff)
        return {"b": other, "target_tokens": target, "k": k, "b_mean_tokens": r6(mean_tokens),
                "a_recall": r6(math.fsum(rec_a) / len(rec_a)),
                "b_recall": r6(math.fsum(vb) / len(vb)),
                "diff": r6(math.fsum(diff) / len(diff)), "ci": list(ci) if ci else None,
                "n": len(diff)}

    out: dict[str, Any] = {
        "format": "conformal-rule-selection-experiments/1",
        "corpus": {"name": corpus.manifest.name, "version": corpus.manifest.version,
                   "sha256": corpus.manifest.sha256, "rules": len(corpus.rules),
                   "tasks": len(corpus.tasks)},
        "split": {"cutoff": cutoff.isoformat(), "train": len(train_ids),
                  "test": len(test_ids), "cold_start": len(cold_ids),
                  "reassigned_groups": split.reassigned_groups,
                  "straddling_groups": split.straddling_groups(),
                  "rules_after_cutoff": len(split.new_rules)},
        "bootstrap": {"resamples": RESAMPLES, "seed": SEED_BOOT, "confidence": 0.95},
        "seeds": {"bootstrap": SEED_BOOT, "subsampling": SEED_SUB},
        "components": {"rerank": "on" if reranker is not None else f"omitted: {rerank_why}",
                       "headers": "metadata", "depth": DEPTH},
    }

    fast_test = Fast("hybrid+scope", test_ids)
    fast_cold = Fast("hybrid+scope", cold_ids)
    cal = calibration("hybrid+scope", train_ids)
    cal.check_disjoint(test_ids, [by_id[i].incident_group for i in test_ids])

    # ---- Pool structure: the full-pool (lambda_max) risk on both sides. ----
    def full_pool_risk(ids: list[str], base: str) -> dict[str, Any]:
        losses = [task_loss(calibration_task(by_id[i], scored_of(i, base)), None) for i in ids]
        mandatory_only = [task_loss(calibration_task(by_id[i], scored_of(i, base)), math.inf)
                          for i in ids]
        return {"full_pool_risk": r6(math.fsum(losses) / len(losses)),
                "tasks_full_pool_loss_positive": sum(1 for x in losses if x > 0),
                "mandatory_only_risk": r6(math.fsum(mandatory_only) / len(mandatory_only)),
                "n": len(ids)}

    out["pool"] = {b: {"train": full_pool_risk(train_ids, b), "test": full_pool_risk(test_ids, b)}
                   for b in BASES}
    out["minimum_n"] = {str(a): minimum_n(a) for a in (0.05, 0.10, 0.20)}

    # ---- E0: the harness's conformal arms, reproduced, with the matched comparisons. ----
    def arm(alpha: float, weighting: str, calib: Calibration = cal, fast: Fast = fast_test,
            base: str = "hybrid+scope") -> dict[str, Any]:
        th, at = threshold_for(calib, ConformalParams(base=calib.base, alpha=alpha,
                                                      weighting=weighting))
        rec, tok, units = fast.at(th.lambda_hat)
        half = binomial_half_width(1 - alpha, len(rec))
        res = {"alpha": alpha, "weighting": weighting, "kind": th.kind,
               "lambda_hat": th.record_value, "n": th.n, "n_effective": th.n_effective,
               "corrected_risk": r6(th.corrected_risk), "empirical_risk": r6(th.empirical_risk),
               "reference_time": at.isoformat() if at else None,
               "recall": entry(rec), "mean_tokens": entry(tok), "set_units": entry(units),
               "half_width": half, "lower_limit": r6(1 - alpha - half) if half else None,
               "units_sd": r6(statistics.pstdev(units)), "units_min": min(units),
               "units_max": max(units)}
        if base == "hybrid+scope" and fast is fast_test:
            res["matched"] = [matched(rec, tok, o) for o in ("hybrid", "hybrid+scope")]
            cr, ct, _ = fast_cold.at(th.lambda_hat)
            res["cold_start"] = {"recall": entry(cr), "mean_tokens": entry(ct)}
        return res

    harness_arms = {}
    for a in HARNESS_ALPHAS:
        harness_arms[f"conformal_a{a:.2f}"] = arm(a, "none")
    harness_arms["conformal_a0.10_recency"] = arm(0.10, "recency")
    harness_arms["conformal_a0.10_window"] = arm(0.10, "window")
    # Cross-check: the fast path equals the library's member lists at alpha 0.1.
    th10, _ = threshold_for(cal, ConformalParams(base="hybrid", alpha=0.10))
    lib_rec, lib_tok = [], []
    for i in test_ids:
        members = conformal_members(scored_of(i, "hybrid+scope").pairs, th10.lambda_hat)
        chosen = set(cached[i]["hybrid+scope"]["m"]) | set(members)
        lib_rec.append(recall(chosen, applicable[i]))
        lib_tok.append(float(sum(tokens[r] for r in chosen)))
    fr, ft, _ = fast_test.at(th10.lambda_hat)
    assert all(abs(x - y) < 1e-12 for x, y in zip(fr, lib_rec)), "fast recall differs"
    assert all(abs(x - y) < 1e-9 for x, y in zip(ft, lib_tok)), "fast tokens differ"
    out["E0_harness_arms"] = harness_arms

    # ---- E1: alpha sweep (held-out recall against 1 - alpha). ----
    out["E1_alpha_sweep"] = [arm(a, "none") for a in ALPHA_GRID]

    # ---- E2: calibration size (seeded subsamples of the training side). ----
    rng = random.Random(SEED_SUB)
    sizes = []
    for n in CAL_SIZES:
        recs, toks, kinds = [], [], {}
        for _ in range(CAL_DRAWS if n < len(cal.tasks) else 1):
            sub = rng.sample(list(cal.tasks), n) if n < len(cal.tasks) else list(cal.tasks)
            th = crc_threshold(Calibration(tasks=tuple(sub), base=cal.base, score=cal.score,
                                           source="subsample"), 0.10)
            rec, tok, _ = fast_test.at(th.lambda_hat)
            recs.append(math.fsum(rec) / len(rec))
            toks.append(math.fsum(tok) / len(tok))
            kinds[th.kind] = kinds.get(th.kind, 0) + 1
        qs = sorted(recs)

        def q(p: float, xs: list[float] = qs) -> float:
            pos = p * (len(xs) - 1)
            lo = math.floor(pos)
            hi = min(lo + 1, len(xs) - 1)
            return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)

        sizes.append({"n": n, "draws": len(recs), "recall_mean": r6(statistics.fmean(recs)),
                      "recall_sd": r6(statistics.pstdev(recs)), "recall_q05": r6(q(0.05)),
                      "recall_q25": r6(q(0.25)), "recall_q50": r6(q(0.5)),
                      "recall_q75": r6(q(0.75)), "recall_q95": r6(q(0.95)),
                      "share_at_least_0.9": r6(sum(1 for x in recs if x >= 0.9) / len(recs)),
                      "tokens_mean": r6(statistics.fmean(toks)),
                      "tokens_q05": r6(sorted(toks)[int(0.05 * (len(toks) - 1))]),
                      "tokens_q95": r6(sorted(toks)[int(0.95 * (len(toks) - 1))]),
                      "kinds": kinds})
    out["E2_calibration_size"] = {"alpha": 0.10, "seed": SEED_SUB, "sizes": sizes}

    # ---- E2b: exchangeable control: random grouped splits of all 640 tasks. ----
    all_ids = [t.id for t in tasks]
    fast_all = Fast("hybrid+scope", all_ids)
    cal_all = calibration("hybrid+scope", all_ids, "all")
    units: dict[str, list[int]] = {}
    for idx, t in enumerate(tasks):
        units.setdefault(t.incident_group or t.id, []).append(idx)
    keys = sorted(units)
    rng = random.Random(SEED_SUB + 1)
    draws = []
    for _ in range(SPLIT_DRAWS):
        order = keys[:]
        rng.shuffle(order)
        cal_idx: list[int] = []
        test_idx: list[int] = []
        for k in order:
            (cal_idx if len(cal_idx) < len(train_ids) else test_idx).extend(units[k])
        th = crc_threshold(Calibration(tasks=tuple(cal_all.tasks[i] for i in cal_idx),
                                       base=cal.base, score=cal.score, source="random"), 0.10)
        rows = fast_all.rows
        sel = []
        for i in test_idx:
            row = rows[i]
            j = _count_le(row["neg"], -th.lambda_hat) if th.lambda_hat is not None and \
                not math.isinf(th.lambda_hat) else None
            hits = row["full_hit"] if j is None else row["cum_hit"][j]
            sel.append((row["m_hits"] + hits) / row["n_app"] if row["n_app"] else 1.0)
        draws.append({"lambda_hat": th.record_value, "n_cal": len(cal_idx),
                      "n_test": len(test_idx), "recall": math.fsum(sel) / len(sel)})
    rec_draws = [d["recall"] for d in draws]
    lam_draws = [d["lambda_hat"] for d in draws if d["lambda_hat"] is not None]
    out["E2b_random_splits"] = {
        "alpha": 0.10, "draws": SPLIT_DRAWS, "seed": SEED_SUB + 1,
        "recall_mean": r6(statistics.fmean(rec_draws)),
        "recall_sd": r6(statistics.pstdev(rec_draws)),
        "recall_se_of_mean": r6(statistics.pstdev(rec_draws) / math.sqrt(len(rec_draws))),
        "recall_min": r6(min(rec_draws)), "recall_max": r6(max(rec_draws)),
        "share_below_0.9": r6(sum(1 for x in rec_draws if x < 0.9) / len(rec_draws)),
        "lambda_values": {str(v): lam_draws.count(v) for v in sorted(set(lam_draws))},
        "recalls": [r6(x) for x in rec_draws]}

    # ---- E3: per-task missed fraction at alpha 0.1, and recall by tag and reason. ----
    rec10, tok10, units10 = fast_test.at(th10.lambda_hat)
    miss = [1 - x for x in rec10]
    k_star = next(m["k"] for m in harness_arms["conformal_a0.10"]["matched"]
                  if m["b"] == "hybrid+scope")
    fixed_rec = [depth_recall(r, k_star) for r in fixed["hybrid+scope"]]
    by_tag: dict[str, dict[str, Any]] = {}
    tags = sorted({tag for i in test_ids for tag in by_id[i].tags})
    for tag in tags:
        sel = [j for j, i in enumerate(test_ids) if tag in by_id[i].tags]
        by_tag[tag] = {"conformal": entry([rec10[j] for j in sel]),
                       "fixed_depth": entry([fixed_rec[j] for j in sel]),
                       "diff": entry([rec10[j] - fixed_rec[j] for j in sel])}
    by_reason: dict[str, dict[str, Any]] = {}
    for reason in sorted({r for i in test_ids for r in reasons[i].values()}):
        vals, vals_f = [], []
        for j, i in enumerate(test_ids):
            app_r = {rid for rid, why in reasons[i].items() if why == reason}
            if not app_r:
                continue
            members = set(conformal_members(scored_of(i, "hybrid+scope").pairs, th10.lambda_hat))
            chosen = set(cached[i]["hybrid+scope"]["m"]) | members
            vals.append(recall(chosen, app_r))
            e = cached[i]["hybrid+scope"]
            chosen_f = set(e["m"]) | set(e["ranked"][:k_star])
            vals_f.append(recall(chosen_f, app_r))
        by_reason[reason] = {"conformal": entry(vals), "fixed_depth": entry(vals_f)}
    out["E3_per_task"] = {
        "alpha": 0.10, "missed_fraction": [r6(x) for x in miss],
        "share_zero_miss": r6(sum(1 for x in miss if x == 0) / len(miss)),
        "share_above_alpha": r6(sum(1 for x in miss if x > 0.10) / len(miss)),
        "share_above_0.25": r6(sum(1 for x in miss if x > 0.25) / len(miss)),
        "share_above_0.5": r6(sum(1 for x in miss if x > 0.5) / len(miss)),
        "fixed_depth_k": k_star,
        "fixed_depth_missed_fraction": [r6(1 - x) for x in fixed_rec],
        "units": units10, "tokens": tok10,
        "corr_units_recall": r6(_corr(units10, rec10)),
        "by_tag": by_tag, "by_reason": by_reason}

    # ---- E4: the threshold without the scope layer (ablation). ----
    fast_noscope = Fast("hybrid", test_ids)
    cal_noscope = calibration("hybrid", train_ids)
    e4 = []
    for a in HARNESS_ALPHAS:
        res = arm(a, "none", cal_noscope, fast_noscope, "hybrid")
        # matched against the scope-gated fixed-depth ranking
        rec, tok, _ = fast_noscope.at(threshold_for(cal_noscope, ConformalParams(
            base="hybrid", alpha=a))[0].lambda_hat)
        res["matched"] = [matched(rec, tok, o) for o in ("hybrid", "hybrid+scope")]
        e4.append(res)
    out["E4_no_scope_layer"] = e4

    # ---- Paired differences for the ablation table (test subset, alpha 0.1). ----
    def paired(a: list[float], b: list[float]) -> dict[str, Any]:
        d = [x - y for x, y in zip(a, b, strict=True)]
        ci = boot(len(d)).interval(d)
        return {"diff": r6(math.fsum(d) / len(d)), "ci": list(ci) if ci else None, "n": len(d)}

    rec_none, tok_none, _ = fast_test.at(th10.lambda_hat)
    pairs_out: dict[str, Any] = {}
    for w in ("recency", "window"):
        thw, _ = threshold_for(cal, ConformalParams(base="hybrid", alpha=0.10, weighting=w))
        rw, tw, _ = fast_test.at(thw.lambda_hat)
        pairs_out[f"{w}_minus_none"] = {"recall": paired(rw, rec_none),
                                        "tokens": paired(tw, tok_none)}
    thn, _ = threshold_for(cal_noscope, ConformalParams(base="hybrid", alpha=0.10))
    rn, tn, _ = fast_noscope.at(thn.lambda_hat)
    pairs_out["no_scope_layer_minus_full"] = {"recall": paired(rn, rec_none),
                                              "tokens": paired(tn, tok_none)}
    out["ablation_pairs"] = pairs_out

    # ---- E5: the base scorer. ----
    e5 = {}
    for b in ("hybrid+scope", "bm25+scope", "scope_table", "static_set+scope"):
        calb = calibration(b, train_ids)
        fb = Fast(b, test_ids)
        e5[b] = {"score": calb.score,
                 "arms": [arm(a, "none", calb, fb, b) for a in HARNESS_ALPHAS]}
    out["E5_base_scorer"] = e5

    # ---- E6: truncation to the token limit against the preflight. ----
    e6 = []
    for a in HARNESS_ALPHAS:
        th, _ = threshold_for(cal, ConformalParams(base="hybrid", alpha=a))
        for budget in BUDGETS:
            trunc, full_text, present, silent, outcomes = [], [], [], 0, {}
            for i in test_ids:
                app = applicable[i]
                m = cached[i]["hybrid+scope"]["m"]
                members = conformal_members(scored_of(i, "hybrid+scope").pairs, th.lambda_hat)
                whole = set(m) | set(members)
                # truncation: M then the members in order, whole units while they fit
                chosen = list(m)
                used = sum(tokens[r] for r in m)
                if used <= budget:
                    for rid in members:
                        if rid in set(m):
                            continue
                        if used + tokens[rid] <= budget:
                            chosen.append(rid)
                            used += tokens[rid]
                rt = recall(set(chosen), app)
                trunc.append(rt)
                if rt < recall(whole, app):
                    silent += 1
                res = preflight(by_id[i].query, rules_of[i], m, members, estimator,
                                budget=budget)
                outcomes[res.record.outcome] = outcomes.get(res.record.outcome, 0) + 1
                full_text.append(recall({u.rule_id for u in res.delivered
                                         if not u.compressed}, app))
                present.append(recall({u.rule_id for u in res.delivered}, app))
            e6.append({"alpha": a, "budget": budget, "truncation_recall": entry(trunc),
                       "preflight_full_text_recall": entry(full_text),
                       "preflight_present_recall": entry(present),
                       "tasks_truncation_loses_applicable": silent, "outcomes": outcomes,
                       "n": len(test_ids)})
    out["E6_truncation_vs_preflight"] = e6

    # ---- E7: drift: held-out recall by month after the cutoff, three weightings. ----
    months = sorted({by_id[i].timestamp.strftime("%Y-%m") for i in test_ids})
    e7: dict[str, Any] = {"months": months, "arms": {}}
    for w in ("none", "recency", "window"):
        th, _ = threshold_for(cal, ConformalParams(base="hybrid", alpha=0.10, weighting=w))
        rec, _, _ = fast_test.at(th.lambda_hat)
        per = []
        for mth in months:
            vals = [rec[j] for j, i in enumerate(test_ids)
                    if by_id[i].timestamp.strftime("%Y-%m") == mth]
            per.append({"month": mth, **entry(vals)})
        e7["arms"][w] = {"lambda_hat": th.record_value, "by_month": per}
    # in-sample loss of the training side by quarter at the unweighted threshold
    fast_train = Fast("hybrid+scope", train_ids)
    rec_train, _, _ = fast_train.at(th10.lambda_hat)
    quarters = sorted({f"{by_id[i].timestamp.year}-Q{(by_id[i].timestamp.month - 1) // 3 + 1}"
                       for i in train_ids})
    e7["train_by_quarter"] = []
    for qtr in quarters:
        vals = [rec_train[j] for j, i in enumerate(train_ids)
                if f"{by_id[i].timestamp.year}-Q{(by_id[i].timestamp.month - 1) // 3 + 1}" == qtr]
        e7["train_by_quarter"].append({"quarter": qtr, **entry(vals)})
    out["E7_drift"] = e7

    # ---- E8: the corrected calibration risk against the threshold; score structure. ----
    distinct = sorted({s for t in cal.tasks for s in t.scores if s is not None}, reverse=True)
    n_cal = len(cal.tasks)
    curve = []
    for s in [math.inf, *distinct]:
        losses = [task_loss(t, s) for t in cal.tasks]
        emp = math.fsum(losses) / n_cal
        curve.append({"t": None if math.isinf(s) else s, "empirical": r6(emp),
                      "corrected": r6((emp * n_cal + 1.0) / (n_cal + 1))})
    full = [task_loss(t, None) for t in cal.tasks]
    structure = {}
    for name, a in harness_arms.items():
        lam = a["lambda_hat"]
        both = single = 0
        for i in test_ids:
            comp = cached[i]["hybrid+scope"]["comp"]
            for rid in conformal_members(scored_of(i, "hybrid+scope").pairs, lam):
                b25, dn = comp[rid]
                if b25 is not None and dn is not None:
                    both += 1
                else:
                    single += 1
        structure[name] = {"lambda_hat": lam,
                           "single_component_rank": r6(1 / lam - 60) if lam else None,
                           "members_both_components": both,
                           "members_one_component": single}
    out["E8_threshold_curve"] = {
        "n": n_cal, "points": curve,
        "full_pool_empirical": r6(math.fsum(full) / n_cal),
        "full_pool_corrected": r6((math.fsum(full) + 1.0) / (n_cal + 1)),
        "structure": structure}

    # ---- Fixed-depth curves on the test subset (recall and mean tokens against k). ----
    curves = {}
    for b, rows in fixed.items():
        pts = []
        for k in range(0, CURVE_K + 1):
            pts.append({"k": k,
                        "mean_tokens": r6(statistics.fmean(r[0][min(k, len(r[0]) - 1)]
                                                           for r in rows)),
                        "recall": r6(statistics.fmean(depth_recall(r, k) for r in rows))})
        curves[b] = pts
    out["curves_test"] = curves

    # ---- Reproduction of the harness's own run (adra.context.evaluate) on the arms used. ----
    if not args.no_harness:
        from adra.context.evaluate import evaluate

        h_started = time.perf_counter()
        res = evaluate(corpus, ["static_set", "hybrid", "hybrid+scope", "conformal_a0.05",
                                "conformal_a0.10", "conformal_a0.20",
                                "conformal_a0.10_recency", "conformal_a0.10_window"],
                       settings)
        out["harness_rerun"] = {
            "wall_time_s": round(time.perf_counter() - h_started, 1),
            "criteria": [c for c in res["criteria"] if c["name"].startswith("Scope")],
            "conformal_arms": [{"name": x["name"], "threshold": x["threshold"],
                                "test_recall": x["metrics"]["test"]["recall"],
                                "test_mean_tokens": x["metrics"]["test"]["mean_tokens"]}
                               for x in res["conformal"]["arms"]],
            "matched": res["conformal"]["matched"],
            "versions": res["run_info"]["versions"]}

    out["run_info"] = {"adra": version, "python": platform.python_version(),
                       "packages": {p: _ver(p) for p in ("bm25s", "fastembed", "onnxruntime",
                                                         "numpy", "pydantic")},
                       "ranking_seconds": round(rank_seconds, 1),
                       "rankings_from_cache": rank_seconds < 5.0,
                       "wall_time_s": round(time.perf_counter() - started, 1)}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"run_experiments: wrote {args.out} (adra {version}, "
          f"{out['run_info']['wall_time_s']} s)")
    return 0


def _count_le(sorted_values: list[float], x: float) -> int:
    """How many values of the ascending list are at most x."""
    lo, hi = 0, len(sorted_values)
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_values[mid] <= x:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _corr(x: list[float], y: list[float]) -> float:
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sx = math.sqrt(math.fsum((a - mx) ** 2 for a in x))
    sy = math.sqrt(math.fsum((b - my) ** 2 for b in y))
    return math.fsum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy) if sx and sy else 0.0


def _ver(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


if __name__ == "__main__":
    sys.exit(main())
