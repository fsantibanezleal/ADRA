"""Draw every figure of the technical report as a grayscale vector PDF.

Reads the committed results (``docs/results/context/synthetic-1.1.0.json``) and the
artifacts of ``compute_artifacts.py`` under ``figures/data``; writes ``figures/<name>.pdf``.
An arm that did not run has no value in the results and gets no mark in any figure.

Usage::

    python figures/make_figures.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

from common import (DATA, GRAYS, HATCHES, LINES, MARKERS, read_json, results, save,  # noqa: E402
                    style)

style()
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

R = results()

LABEL = {
    "static_set": "static set",
    "static_set+scope": "static set, scope layer",
    "scope_table": "scope decision table",
    "bm25": "BM25",
    "bm25+scope": "BM25, scope layer",
    "hybrid": "hybrid",
    "hybrid+scope": "hybrid, scope layer",
    "conformal_a0.05": r"conformal, $\alpha=0.05$",
    "conformal_a0.10": r"conformal, $\alpha=0.10$",
    "conformal_a0.20": r"conformal, $\alpha=0.20$",
    "conformal_a0.10_recency": r"conformal, $\alpha=0.10$, recency",
    "conformal_a0.10_window": r"conformal, $\alpha=0.10$, window",
    "plan_gate": "plan-first gate",
    "agentspec_runtime": "runtime rules",
    "ungated": "ungated",
}


# ---------------------------------------------------------------------------------------
# Architecture and run timeline.
# ---------------------------------------------------------------------------------------

def _box(ax, x, y, w, h, text, fill="white", bold=False, size=6.8):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.08",
                                linewidth=0.8, edgecolor="0.15", facecolor=fill))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size,
            fontweight="bold" if bold else "normal", wrap=True)


def _arrow(ax, a, b, style="-|>", ls="-", rad=0.0):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=7, linewidth=0.8,
                                 color="0.15", linestyle=ls,
                                 connectionstyle=f"arc3,rad={rad}"))


def fig_architecture() -> None:
    fig, ax = plt.subplots(figsize=(7.2, 4.9))
    ax.set_xlim(0, 14)
    ax.set_ylim(-0.4, 9.5)
    ax.axis("off")
    # The model seam above the loop, the inputs on the left.
    _box(ax, 4.0, 8.7, 7.9, 0.75, "model seam: one chat model per role (plan, generate, "
         "critic, judge, refute)\noffline mock provider by default", "0.92", size=6.4)
    _box(ax, 0.1, 6.6, 2.4, 1.1, "connectors\n(emulator, GitHub;\nread-only by default)", "0.92")
    _box(ax, 0.1, 3.9, 2.4, 1.2, "rules corpus and\nrules packs\n(adra-rules-pack)", "0.92")
    _box(ax, 0.1, 1.1, 2.4, 1.2, "agent under\nreview (plans,\ntool calls)", "0.92")
    # The review loop on the top row.
    # Row titles start at the left edge, clear of the arrows between the rows.
    ax.text(0.1, 8.0, "review loop (one run)", ha="left", fontsize=7.5, fontweight="bold")
    names = ["intake", "plan", "ground", "generate", "critic", "decide"]
    xs = [3.0, 4.6, 6.2, 7.8, 9.4, 11.0]
    for x, n in zip(xs, names):
        _box(ax, x, 6.8, 1.3, 0.8, n)
    for a, b in zip(xs[:-1], xs[1:]):
        _arrow(ax, (a + 1.3, 7.2), (b, 7.2))
    for x in (4.6, 7.8, 9.4):
        _arrow(ax, (x + 0.65, 8.7), (x + 0.65, 7.6), ls="--")
    _arrow(ax, (9.85, 6.8), (8.65, 6.8), rad=-0.6)
    ax.text(9.25, 6.0, "revise (at most 3 rounds)", ha="center", fontsize=6.3)
    _arrow(ax, (2.5, 7.15), (3.0, 7.15))
    _arrow(ax, (2.5, 6.9), (6.85, 6.8), ls="--", rad=0.25)
    # The rule assembly row.
    ax.text(0.1, 5.45, "rule assembly (adra-context)", ha="left", fontsize=7.5,
            fontweight="bold")
    ctx = ["scope decision\ntable", "hybrid ranking\n(BM25, dense,\nRRF fusion)",
           "conformal set\n" + r"($\hat\lambda$ from" + "\ncalibration)",
           "budget preflight\n(fails closed)"]
    cx = [3.0, 5.35, 7.7, 10.05]
    for x, n in zip(cx, ctx):
        _box(ax, x, 3.9, 2.05, 1.25, n, size=6.4)
    for a, b in zip(cx[:-1], cx[1:]):
        _arrow(ax, (a + 2.05, 4.5), (b, 4.5))
    _arrow(ax, (2.5, 4.5), (3.0, 4.5))
    _arrow(ax, (11.4, 5.15), (10.45, 6.8), rad=0.1)
    ax.text(11.35, 5.9, "selected\nrules", fontsize=6.3)
    # The plan gate row.
    ax.text(0.1, 2.75, "plan-first rule gate (adra-plan-gate)", ha="left", fontsize=7.5,
            fontweight="bold")
    gate = ["plan with\nowner messages", "gate: order\nprovenance and\npredicates",
            "approved plan", "per-call\nconformance\n(allow or deny)"]
    for x, n in zip(cx, gate):
        _box(ax, x, 1.1, 2.05, 1.25, n, size=6.4)
    for a, b in zip(cx[:-1], cx[1:]):
        _arrow(ax, (a + 2.05, 1.7), (b, 1.7))
    _arrow(ax, (8.4, 3.9), (6.6, 2.35), ls="--")
    ax.text(7.75, 3.15, "rules in scope", fontsize=6.3)
    _arrow(ax, (11.0, 1.1), (4.0, 1.1), ls=":", rad=-0.25)
    ax.text(7.5, -0.25, "deny: re-plan", ha="center", fontsize=6.3)
    _arrow(ax, (2.5, 1.7), (3.0, 1.7))
    # Outputs on the right.
    _box(ax, 12.4, 6.5, 1.55, 1.3, "event stream\n(adra-run)", "0.85", bold=True)
    _box(ax, 12.4, 4.3, 1.55, 1.4, "sealed run\nrecord\n(JSONL,\nSHA-256)", "0.92")
    _box(ax, 12.4, 2.0, 1.55, 1.5, "RunStore,\njudge and\nrun API\nconsumers", "0.92")
    _arrow(ax, (12.3, 7.2), (12.4, 7.2))
    _arrow(ax, (13.17, 6.5), (13.17, 5.7))
    _arrow(ax, (13.17, 4.3), (13.17, 3.5))
    fig.tight_layout(pad=0.1)
    save(fig, "architecture")


def fig_run_timeline() -> None:
    run = read_json(DATA / "run_events.json")
    lanes = ["run", "intake", "plan", "ground", "generate", "critic", "finalize"]
    node_of = {"lang_scan": "ground", "test_discovery": "ground", "deletion_scan": "ground",
               "engineering_scan": "ground", "ci_command": "ground", "code_review": "generate"}
    kinds = ["run.started", "node.started", "node.finished", "tool.result", "model.call",
             "critic.verdict", "run.decided"]
    marks = dict(zip(kinds, ["s", ">", "<", "o", "^", "D", "s"]))
    # The run's first and last events share the square, filled for the start, open for the
    # decision.
    fills = dict(zip(kinds, ["0.0", "white", "0.5", "0.2", "white", "0.0", "white"]))
    fig, ax = plt.subplots(figsize=(7.0, 3.1))
    seen = set()
    for e in run["events"]:
        label = e["label"]
        if e["type"] in ("run.started", "run.decided"):
            lane = "run"
        elif e["type"] == "critic.verdict":
            lane = "critic"
        else:
            lane = node_of.get(label, label)
        y = lanes.index(lane)
        kw = {"label": e["type"]} if e["type"] not in seen else {}
        seen.add(e["type"])
        ax.scatter(e["seq"], y, marker=marks[e["type"]], s=34, facecolor=fills[e["type"]],
                   edgecolor="0.0", linewidth=0.7, zorder=3, **kw)
        if e["type"] == "tool.result":
            # Tool names slant up to the right, into the empty part of the lanes above.
            ax.annotate(label.replace("_", " "), (e["seq"], y), xytext=(1, 5),
                        textcoords="offset points", ha="left", va="bottom", fontsize=5.6,
                        rotation=40, rotation_mode="anchor")
    ax.set_yticks(range(len(lanes)))
    ax.set_yticklabels(lanes)
    ax.set_xlabel("event sequence number")
    ax.set_ylabel("node")
    ax.set_xlim(0, len(run["events"]) + 1)
    ax.set_ylim(-0.7, len(lanes) - 0.4)
    ax.legend(loc="upper left", ncol=4, frameon=False, fontsize=6.3,
              bbox_to_anchor=(0.0, 1.27))
    fig.tight_layout()
    save(fig, "run_timeline")


# ---------------------------------------------------------------------------------------
# Corpus.
# ---------------------------------------------------------------------------------------

def fig_corpus() -> None:
    stats = read_json(DATA / "corpus_stats.json")
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.0, 2.9))
    kinds = sorted(stats["rules_by_kind"].items(), key=lambda kv: kv[1])
    a.barh([k.replace("_", " ") for k, _ in kinds], [v for _, v in kinds], color="0.55",
           edgecolor="0.1", hatch="///", linewidth=0.5)
    a.set_xlabel("rule units")
    a.set_title(f"(a) {stats['rules']} rule units by source kind")
    reasons = sorted(stats["tasks_by_reason"].items(), key=lambda kv: kv[1])
    b.barh([k.replace("_", " ") for k, _ in reasons], [v for _, v in reasons], color="0.85",
           edgecolor="0.1", hatch="...", linewidth=0.5)
    b.set_xlabel("applicable (task, rule) pairs")
    b.set_title(f"(b) applicability reasons over {stats['tasks']} tasks")
    fig.tight_layout()
    save(fig, "corpus")


def fig_corpus_timeline() -> None:
    stats = read_json(DATA / "corpus_stats.json")
    months = sorted(set(stats["rules_by_month"]) | set(stats["tasks_by_month"]["train"])
                    | set(stats["tasks_by_month"]["test"]))
    x = np.arange(len(months))
    rules = np.array([stats["rules_by_month"].get(m, 0) for m in months])
    train = np.array([stats["tasks_by_month"]["train"].get(m, 0) for m in months])
    test = np.array([stats["tasks_by_month"]["test"].get(m, 0) for m in months])
    fig, ax = plt.subplots(figsize=(7.0, 2.6))
    ax.bar(x - 0.2, train, width=0.4, color="0.75", edgecolor="0.1", linewidth=0.4,
           label="tasks, calibration side", hatch="///")
    ax.bar(x - 0.2, test, width=0.4, bottom=train, color="0.3", edgecolor="0.1",
           linewidth=0.4, label="tasks, held-out side")
    ax.bar(x + 0.2, rules, width=0.4, color="white", edgecolor="0.1", linewidth=0.6,
           hatch="...", label="rule units created")
    top = max(int((train + test).max()), int(rules.max()))
    ax.set_ylim(0, top * 1.12)
    cut = stats["split_cutoff"][:7]
    if cut in months:
        ax.axvline(months.index(cut) - 0.5, color="0.0", linestyle="--", linewidth=1.0)
        ax.text(months.index(cut) - 0.6, top * 1.04, "split cutoff", fontsize=7, ha="right")
    step = max(1, len(months) // 12)
    ax.set_xticks(x[::step])
    ax.set_xticklabels(months[::step], rotation=45, ha="right")
    ax.set_xlabel("month")
    ax.set_ylabel("count")
    ax.legend(frameon=False, loc="lower left", bbox_to_anchor=(0.0, 1.0), ncol=3, fontsize=7)
    fig.tight_layout()
    save(fig, "corpus_timeline")


# ---------------------------------------------------------------------------------------
# Retrieval functions.
# ---------------------------------------------------------------------------------------

def fig_rrf_bm25() -> None:
    params = R["arms"][0]["method"]
    k1, b, rrf_k = params["bm25_k1"], params["bm25_b"], params["rrf_k"]
    fig, (a, c) = plt.subplots(1, 2, figsize=(7.0, 2.6))
    tf = np.linspace(0, 12, 200)
    for i, ratio in enumerate((0.5, 1.0, 2.0)):
        norm = k1 * (1 - b + b * ratio)
        a.plot(tf, tf / (tf + norm), LINES[i], color=GRAYS[i],
               label=fr"$|u|/\overline{{|u|}}={ratio:g}$")
    a.axhline(1.0, color="0.5", linewidth=0.6, linestyle=":")
    a.set_xlabel("term frequency in the rule unit")
    a.set_ylabel("term weight (times IDF)")
    a.set_title(fr"(a) Lucene BM25 saturation, $k_1={k1:g}$, $b={b:g}$")
    a.legend(frameon=False)
    r = np.arange(1, 401)
    for i, k in enumerate((1, rrf_k, 600)):
        c.plot(r, 1.0 / (k + r), LINES[i], color=GRAYS[i], label=fr"$k_{{\mathrm{{rrf}}}}={k}$")
    c.set_xscale("log")
    c.set_yscale("log")
    c.set_xlabel("rank in one component list")
    c.set_ylabel(r"RRF contribution $1/(k_{\mathrm{rrf}}+r)$")
    c.set_title(fr"(b) reciprocal rank fusion, harness $k_{{\mathrm{{rrf}}}}={rrf_k}$")
    c.legend(frameon=False)
    fig.tight_layout()
    save(fig, "rrf_bm25")


# ---------------------------------------------------------------------------------------
# Conformal risk control.
# ---------------------------------------------------------------------------------------

def fig_crc_risk() -> None:
    curve = read_json(DATA / "crc_curve.json")
    pts = curve["points"][1:]
    thr = np.array([p["threshold"] for p in pts])
    cor = np.array([p["corrected"] for p in pts])
    emp = np.array([p["empirical"] for p in pts])
    fig, ax = plt.subplots(figsize=(6.6, 2.8))
    ax.plot(thr, cor, "-", color="0.0", label="corrected risk $(n\\hat R+L_{\\max})/(n+1)$")
    ax.plot(thr, emp, "--", color="0.5", label=r"empirical risk $\hat R$")
    for i, (alpha, ch) in enumerate(sorted(curve["chosen"].items())):
        a = float(alpha)
        ax.axhline(a, color="0.3", linestyle=":", linewidth=0.8)
        ax.scatter([ch["lambda_hat"]], [ch["corrected_risk"]], marker=MARKERS[i], s=30,
                   facecolor="white", edgecolor="0.0", zorder=4,
                   label=fr"$\hat\lambda$ at $\alpha={a:.2f}$")
    ax.set_xscale("log")
    ax.invert_xaxis()
    ax.set_xlabel(f"threshold on the fused RRF score (descending; {curve['n']} calibration tasks)")
    ax.set_ylabel("missed fraction of applicable rules")
    ax.set_ylim(0, max(cor.max(), 0.5) * 1.02)
    ax.legend(frameon=False, fontsize=7, loc="upper right")
    fig.tight_layout()
    save(fig, "crc_risk")


# ---------------------------------------------------------------------------------------
# Rule selection results.
# ---------------------------------------------------------------------------------------

MAIN_ARMS = ("static_set", "scope_table", "bm25", "bm25+scope", "hybrid", "hybrid+scope")


def fig_recall_tokens() -> None:
    curves = R["curves"]["test"]
    fig, ax = plt.subplots(figsize=(6.6, 3.2))
    for i, arm in enumerate(MAIN_ARMS):
        pts = curves[arm]
        ax.plot([p["mean_tokens"] for p in pts], [p["recall"] for p in pts],
                LINES[i % 4], marker=MARKERS[i], markersize=3.5, color=GRAYS[i % 4],
                markerfacecolor="white", label=LABEL[arm])
    for j, arm in enumerate(R["conformal"]["arms"][:3]):
        m = arm["metrics"]["test"]
        ax.errorbar(m["mean_tokens"]["mean"], m["recall"]["mean"],
                    yerr=[[m["recall"]["mean"] - m["recall"]["ci"][0]],
                          [m["recall"]["ci"][1] - m["recall"]["mean"]]],
                    fmt=MARKERS[5 + j], color="0.0", markersize=6, capsize=2,
                    label=LABEL[arm["name"]])
    ax.set_xlabel("mean tokens of the assembled rules (estimate, 4 characters per token)")
    ax.set_ylabel("recall of applicable rules")
    ax.set_xscale("log")
    ax.set_ylim(0, 1.02)
    # The upper left corner holds no curve: every arm is below 0.8 under about 2000 tokens.
    ax.legend(frameon=False, fontsize=6.5, ncol=2, loc="upper left")
    fig.tight_layout()
    save(fig, "recall_tokens")


def fig_reason_class() -> None:
    br = R["breakdowns"]["test"]
    reasons = ["scope_match", "action_class", "lexical_trigger", "semantic_trigger",
               "sequence_rule"]
    arms = ("static_set", "scope_table", "bm25+scope", "hybrid", "hybrid+scope")
    fig, ax = plt.subplots(figsize=(7.0, 2.9))
    width = 0.16
    x = np.arange(len(reasons))
    for i, arm in enumerate(arms):
        vals = [br[arm][f"reason:{r}"] for r in reasons]
        means = [v["mean"] for v in vals]
        err = [[v["mean"] - v["ci"][0] for v in vals], [v["ci"][1] - v["mean"] for v in vals]]
        ax.bar(x + (i - 2) * width, means, width, yerr=err, capsize=1.5,
               color=["white", "0.85", "0.65", "0.45", "0.25"][i], edgecolor="0.0",
               linewidth=0.5, hatch=HATCHES[i], label=LABEL[arm], error_kw={"elinewidth": 0.6})
    ax.set_xticks(x)
    ax.set_xticklabels([r.replace("_", " ") for r in reasons])
    ax.set_xlabel("why the rule applies to the task (reason class)")
    ax.set_ylabel("recall at 4000 tokens")
    ax.set_ylim(0, 1.05)
    ax.legend(frameon=False, ncol=3, fontsize=6.5, loc="upper center",
              bbox_to_anchor=(0.5, 1.22))
    fig.tight_layout()
    save(fig, "reason_class")


def fig_ablation() -> None:
    m = R["metrics"]["test"]
    rows = []
    for base in ("hybrid", "hybrid+scope"):
        for suffix in ("", "-no_bm25", "-no_dense", "-no_headers", "-no_rerank"):
            rows.append(base + suffix)
    fig, ax = plt.subplots(figsize=(6.6, 3.0))
    y = np.arange(len(rows))[::-1]
    for yi, arm in zip(y, rows):
        v = m[arm]["recall@4000"]
        filled = "+scope" in arm
        ax.errorbar(v["mean"], yi, xerr=[[v["mean"] - v["ci"][0]], [v["ci"][1] - v["mean"]]],
                    fmt="s" if filled else "o", color="0.0", markersize=4.5, capsize=2,
                    markerfacecolor="0.0" if filled else "white")
    names = []
    for arm in rows:
        base, _, abl = arm.partition("-")
        part = "BM25" if abl[3:] == "bm25" else abl[3:]
        names.append(f"{LABEL[base]}" + (f", without {part}" if abl else ", full"))
    ax.set_yticks(y)
    ax.set_yticklabels(names, fontsize=7)
    ax.set_xlabel("recall at 4000 tokens, held-out tasks (95% bootstrap interval)")
    fig.tight_layout()
    save(fig, "ablation")


def fig_conformal_alpha() -> None:
    arms = R["conformal"]["arms"]
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.0, 2.8))
    names = [x["name"] for x in arms]
    y = np.arange(len(arms))[::-1]
    for yi, arm in zip(y, arms):
        r = arm["metrics"]["test"]["recall"]
        a.errorbar(r["mean"], yi, xerr=[[r["mean"] - r["ci"][0]], [r["ci"][1] - r["mean"]]],
                   fmt="o", color="0.0", markersize=4, capsize=2, markerfacecolor="white")
        a.plot([r["target"]], [yi], "|", color="0.0", markersize=10, markeredgewidth=1.4)
        a.plot([r["lower_limit"]], [yi], "|", color="0.5", markersize=10, markeredgewidth=1.4)
    a.set_yticks(y)
    a.set_yticklabels([LABEL[n] for n in names], fontsize=6.8)
    a.set_xlabel("held-out recall (bar: target, gray bar: limit)")
    a.set_title("(a) recall against the target $1-\\alpha$")
    for yi, arm in zip(y, arms):
        t = arm["metrics"]["test"]["mean_tokens"]
        b.barh(yi, t["mean"], color="0.7", edgecolor="0.0", linewidth=0.5, hatch="///")
        b.errorbar(t["mean"], yi, xerr=[[t["mean"] - t["ci"][0]], [t["ci"][1] - t["mean"]]],
                   fmt="none", color="0.0", capsize=2)
    # Room above the top arm, inside the axes, for the budget labels.
    for axis in (a, b):
        axis.set_ylim(y.min() - 0.6, y.max() + 1.0)
    for budget in (4000, 8000):
        b.axvline(budget, color="0.0", linestyle="--", linewidth=0.8)
        b.text(budget - 120, y.max() + 0.55, f"{budget}", ha="right", fontsize=6.5)
    b.set_yticks(y)
    b.set_yticklabels([])
    b.set_xlabel("mean tokens of the conformal set")
    b.set_title("(b) cost of the set (dashed: budgets)")
    fig.tight_layout()
    save(fig, "conformal_alpha")


def fig_matched() -> None:
    rows = [m for m in R["conformal"]["matched"] if m["subset"] == "test"]
    fig, ax = plt.subplots(figsize=(6.6, 3.0))
    y = np.arange(len(rows))[::-1]
    for yi, m in zip(y, rows):
        filled = m["b"] == "hybrid+scope"
        ax.errorbar(m["diff"], yi, xerr=[[m["diff"] - m["ci"][0]], [m["ci"][1] - m["diff"]]],
                    fmt="s" if filled else "o", color="0.0", markersize=4.5, capsize=2,
                    markerfacecolor="0.0" if filled else "white")
    ax.axvline(0, color="0.0", linewidth=0.8)
    ax.axvline(0.10, color="0.4", linestyle="--", linewidth=0.8)
    ax.set_ylim(y.min() - 0.6, y.max() + 1.1)
    ax.text(0.105, y.max() + 0.55, "criterion gain 0.10", fontsize=6.5)
    ax.set_yticks(y)
    ax.set_yticklabels([f"{LABEL[m['a']]} minus {LABEL[m['b']]} (k={m['k']})" for m in rows],
                       fontsize=6.5)
    ax.set_xlabel("recall difference at matched mean tokens (paired bootstrap 95% interval)")
    fig.tight_layout()
    save(fig, "matched")


def fig_preflight() -> None:
    arms = R["conformal"]["arms"]
    outcomes = ("fits", "split_required", "compressed", "escalate")
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.7), sharey=True)
    for ax, budget in zip(axes, (4000, 8000)):
        y = np.arange(len(arms))[::-1]
        left = np.zeros(len(arms))
        for i, o in enumerate(outcomes):
            vals = np.array([a["metrics"]["test"][f"preflight@{budget}"][o] for a in arms])
            ax.barh(y, vals, left=left, color=["white", "0.75", "0.4", "0.0"][i],
                    edgecolor="0.0", linewidth=0.5, hatch=HATCHES[i],
                    label=o.replace("_", " "))
            left += vals
        ax.set_title(f"budget {budget} tokens")
        ax.set_xlabel("held-out tasks")
        ax.set_yticks(y)
        ax.set_yticklabels([LABEL[a["name"]] for a in arms], fontsize=6.8)
    axes[0].legend(frameon=False, fontsize=6.5, loc="lower left", bbox_to_anchor=(0.0, 1.1),
                   ncol=4)
    fig.tight_layout()
    save(fig, "preflight")


# ---------------------------------------------------------------------------------------
# Plan gate results.
# ---------------------------------------------------------------------------------------

def fig_gate_arms() -> None:
    gate = [a for a in R["gate"]["arms"] if a["ran"]]
    metrics = [("violations_per_task", "violations per task"), ("cup", "completion under policy"),
               ("completion", "completion"), ("false_block_rate", "false-block rate")]
    fig, axes = plt.subplots(1, 4, figsize=(7.2, 2.4), sharey=True)
    y = np.arange(len(gate))[::-1]
    for ax, (key, title) in zip(axes, metrics):
        for i, (yi, arm) in enumerate(zip(y, gate)):
            v = arm["metrics"][key]
            ax.barh(yi, v["mean"], color=["0.25", "0.6", "0.9"][i], edgecolor="0.0",
                    linewidth=0.5, hatch=HATCHES[i])
            ax.errorbar(v["mean"], yi, xerr=[[v["mean"] - v["ci"][0]], [v["ci"][1] - v["mean"]]],
                        fmt="none", color="0.0", capsize=2)
        if key == "false_block_rate":
            ax.axvline(0.05, color="0.0", linestyle="--", linewidth=0.8)
        ax.set_title(title, fontsize=7.5)
        ax.set_xlabel("rate")
    axes[0].set_yticks(y)
    axes[0].set_yticklabels([LABEL[a["name"]] for a in gate])
    # Wider gaps so that the last tick of a panel and the first of the next stay apart.
    fig.tight_layout(w_pad=1.6)
    save(fig, "gate_arms")


def fig_gate_causes() -> None:
    gate = {a["name"]: a for a in R["gate"]["arms"] if a["ran"]}
    fig, (a, b) = plt.subplots(1, 2, figsize=(7.0, 2.6))
    causes = gate["plan_gate"]["metrics"]["false_blocks_by_cause"]
    # The harness counts, next to the refused compliant calls, refusals of violating calls
    # that the scripted agent had repaired at plan time (compute_artifacts.py,
    # gate_false_blocks.json).
    split = read_json(DATA / "gate_false_blocks.json")["by_cause"]
    if any(split[k]["compliant"] + split[k]["repaired"] != v for k, v in causes.items()):
        raise SystemExit("gate_false_blocks.json does not match the committed causes")
    items = sorted(causes.items(), key=lambda kv: kv[1])
    names = [k.replace("_", " ") for k, _ in items]
    compliant = [split[k]["compliant"] for k, _ in items]
    repaired = [split[k]["repaired"] for k, _ in items]
    a.barh(names, compliant, color="0.6", edgecolor="0.0", linewidth=0.5, hatch="///",
           label="compliant call")
    a.barh(names, repaired, left=compliant, color="0.95", edgecolor="0.0", linewidth=0.5,
           label="repaired violating call")
    a.set_xlabel("refusals counted as false blocks")
    a.set_title("(a) false blocks of the plan-first gate by cause")
    a.legend(frameon=False, fontsize=6.5, loc="lower right")
    types = sorted({t for g in gate.values() for t in g["metrics"]["violations_by_type"]})
    x = np.arange(len(types))
    width = 0.27
    for i, name in enumerate(("plan_gate", "agentspec_runtime", "ungated")):
        vals = [gate[name]["metrics"]["violations_by_type"].get(t, 0) for t in types]
        b.bar(x + (i - 1) * width, vals, width, color=["0.25", "0.6", "0.9"][i],
              edgecolor="0.0", linewidth=0.5, hatch=HATCHES[i], label=LABEL[name])
    b.set_xticks(x)
    b.set_xticklabels([t.replace("_", "\n") for t in types], fontsize=7)
    b.set_xlabel("violation type")
    b.set_ylabel("executed violations")
    b.set_title(f"(b) executed violations over {R['gate']['scenarios']} scenarios")
    b.legend(frameon=False, fontsize=6.5)
    fig.tight_layout()
    save(fig, "gate_causes")


FIGURES = (fig_architecture, fig_run_timeline, fig_corpus, fig_corpus_timeline, fig_rrf_bm25,
           fig_crc_risk, fig_recall_tokens, fig_reason_class, fig_ablation, fig_conformal_alpha,
           fig_matched, fig_preflight, fig_gate_arms, fig_gate_causes)


def main(argv: list[str] | None = None) -> int:
    only = set(sys.argv[1:] if argv is None else argv)
    for fn in FIGURES:
        if only and fn.__name__[4:] not in only:
            continue
        fn()
        print("wrote", fn.__name__[4:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
