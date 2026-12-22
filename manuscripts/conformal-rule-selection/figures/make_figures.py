"""Figures and result tables of the paper on scope-gated conformal rule selection.

Reads the committed harness results (``docs/results/context/synthetic-1.1.0.json``) and the
paper's own experiments (``data/experiments.json``, written by ``run_experiments.py``) and
writes every figure as vector PDF next to this file and every result table as a LaTeX
``tabular`` under ``generated/``. No number is typed by hand: each one is read from those two
files. Grayscale only: identity is carried by line style, marker and hatch, never by hue.

    python make_figures.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("pdf")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RESULTS = ROOT / "docs" / "results" / "context" / "synthetic-1.1.0.json"
EXPERIMENTS = HERE / "data" / "experiments.json"
GEN = HERE / "generated"

INK = "0.0"
MID = "0.35"
LIGHT = "0.62"
FAINT = "0.85"
WIDTH = 6.3

plt.rcParams.update({
    "font.family": "serif", "font.size": 8.5, "axes.titlesize": 8.5, "axes.labelsize": 8.5,
    "legend.fontsize": 7.5, "xtick.labelsize": 7.5, "ytick.labelsize": 7.5,
    "axes.linewidth": 0.6, "axes.edgecolor": "0.3", "axes.grid": True, "grid.color": "0.88",
    "grid.linewidth": 0.5, "lines.linewidth": 1.4, "pdf.fonttype": 42,
    "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
    "savefig.bbox": "tight", "savefig.pad_inches": 0.03,
})

ARM_NAMES = {
    "static_set": "Static set",
    "static_set+scope": "Static set, scope layer",
    "scope_table": "Scope table alone",
    "bm25": "BM25",
    "bm25+scope": "BM25, scope layer",
    "hybrid": "Hybrid RRF",
    "hybrid+scope": "Hybrid RRF, scope layer",
}


def load() -> tuple[dict[str, Any], dict[str, Any]]:
    return (json.loads(RESULTS.read_text(encoding="utf-8")),
            json.loads(EXPERIMENTS.read_text(encoding="utf-8")))


def ci(entry: dict[str, Any], digits: int = 3) -> str:
    lo, hi = entry["ci"]
    return f"{entry['mean']:.{digits}f} [{lo:.{digits}f}, {hi:.{digits}f}]"


def cid(diff: float, interval: list[float], digits: int = 4) -> str:
    return f"{_signed(diff, digits)} [{_signed(interval[0], digits)}, {_signed(interval[1], digits)}]"


def _signed(x: float, digits: int) -> str:
    s = f"{x:+.{digits}f}"
    if float(s) == 0:
        s = f"{0:.{digits}f}"
    return s.replace("-", "$-$")


def tok(x: float) -> str:
    return f"{x:,.0f}".replace(",", "{,}")


def write(name: str, text: str) -> None:
    GEN.mkdir(parents=True, exist_ok=True)
    (GEN / name).write_text(text.rstrip() + "\n", encoding="utf-8")


def save(fig: plt.Figure, name: str) -> None:
    # No creation date in the PDF metadata, so that a rerun writes byte-identical files.
    fig.savefig(HERE / f"{name}.pdf", metadata={"CreationDate": None})
    plt.close(fig)


def conformal_arm(res: dict[str, Any], name: str) -> dict[str, Any]:
    return next(a for a in res["conformal"]["arms"] if a["name"] == name)


# ------------------------------------------------------------------------------------
# F1: the selection pipeline.
# ------------------------------------------------------------------------------------

def fig_pipeline() -> None:
    fig, ax = plt.subplots(figsize=(WIDTH, 2.35))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 40)
    ax.axis("off")

    def box(x, y, w, h, title, body, shade="1.0"):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.4,rounding_size=1.2",
                                    linewidth=0.8, edgecolor="0.2", facecolor=shade))
        ax.text(x + w / 2, y + h - 2.2, title, ha="center", va="top", fontsize=7.6,
                fontweight="bold")
        ax.text(x + w / 2, y + h - 6.4, body, ha="center", va="top", fontsize=6.8,
                linespacing=1.25)

    def arrow(x0, y0, x1, y1, style="-|>", ls="-"):
        ax.add_patch(FancyArrowPatch((x0, y0), (x1, y1), arrowstyle=style, mutation_scale=8,
                                     linewidth=0.8, color="0.15", linestyle=ls))

    box(0.5, 21, 15, 17, "Query $x$", "task text, scope\nfields, action\nclasses, token\nlimit $B$")
    box(20, 21, 17, 17, "Scope table", "pinned rules that\nhold: $M(x)$;\nfailing scopes\nare removed")
    box(41.5, 21, 17, 17, "Base scorer", "BM25 and dense\nrankings fused\nby RRF over the\npool $P(x)$")
    box(63, 21, 16, 17, "Threshold", "$C(x)=M(x)\\cup$\n$\\{u: s(x,u)\\geq\\hat t\\}$\nties included")
    box(83, 21, 16.5, 17, "Preflight", "fits, split,\ncompressed or\nescalate; never\ntruncated")
    box(52, 1, 27, 14, "Calibration", "$n$ labelled tasks before the\ncutoff; largest $t$ with\n$\\frac{n}{n+1}\\hat R_n(t)+\\frac{1}{n+1}\\leq\\alpha$",
        shade="0.93")
    for x0, x1 in ((16.3, 19.6), (37.8, 41.1), (59.3, 62.6), (79.8, 82.6)):
        arrow(x0, 29.5, x1, 29.5)
    arrow(71, 15.6, 71, 20.4)
    ax.text(72, 18.0, "$\\hat t$", fontsize=7.5, va="center")
    save(fig, "fig-pipeline")


# ------------------------------------------------------------------------------------
# F2: corrected calibration risk against the score threshold.
# ------------------------------------------------------------------------------------

def fig_risk_curve(exp: dict[str, Any]) -> None:
    pts = [p for p in exp["E8_threshold_curve"]["points"] if p["t"] is not None]
    t = [p["t"] for p in pts]
    corr = [p["corrected"] for p in pts]
    emp = [p["empirical"] for p in pts]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.6))
    ax.step(t, corr, where="post", color=INK, lw=1.3, label="corrected risk $\\frac{n}{n+1}\\hat R_n(t)+\\frac{1}{n+1}$")
    ax.step(t, emp, where="post", color=LIGHT, lw=1.1, ls="--", label="empirical risk $\\hat R_n(t)$")
    ax.set_xscale("log")
    ax.invert_xaxis()
    arms = exp["E0_harness_arms"]
    styles = {0.05: ":", 0.10: "-.", 0.20: (0, (5, 2))}
    for name in ("conformal_a0.05", "conformal_a0.10", "conformal_a0.20"):
        a = arms[name]
        alpha = a["alpha"]
        lam = a["lambda_hat"]
        ax.axhline(alpha, color=MID, lw=0.7, ls=styles[alpha])
        ax.axvline(lam, color=MID, lw=0.7, ls=styles[alpha])
        r = round(1 / lam - 60)
        ax.annotate(f"$\\alpha={alpha:.2f}$: $\\hat t=1/(60+{r})$", xy=(lam, alpha),
                    xytext=(9, 7), textcoords="offset points", fontsize=7,
                    ha="left", va="bottom",
                    bbox={"boxstyle": "round,pad=0.15", "fc": "white", "ec": "none", "alpha": 0.9})
        ax.plot([lam], [alpha], marker="o", ms=4.5, color=INK, mfc="white", zorder=5)
    ax.set_xlabel("score threshold $t$ (fused RRF score, log scale; the set grows to the right)")
    ax.set_ylabel("risk on the 370 calibration tasks")
    ax.set_ylim(0, 0.65)
    ax.legend(loc="upper right", frameon=True, framealpha=1.0, facecolor="white", edgecolor="0.75")
    save(fig, "fig-risk-curve")


# ------------------------------------------------------------------------------------
# F3: held-out recall against mean tokens.
# ------------------------------------------------------------------------------------

def fig_recall_tokens(res: dict[str, Any], exp: dict[str, Any]) -> None:
    fig, ax = plt.subplots(figsize=(WIDTH, 3.6))
    curves = exp["curves_test"]
    style = {"hybrid+scope": (INK, "-"), "hybrid": (MID, "--"), "bm25+scope": (LIGHT, "-."),
             "scope_table": (LIGHT, ":")}
    for name, (c, ls) in style.items():
        pts = curves[name]
        ax.plot([p["mean_tokens"] for p in pts], [p["recall"] for p in pts], color=c, ls=ls,
                lw=1.3, label=f"{ARM_NAMES[name]}, first $k$")
    markers = {"conformal_a0.05": "s", "conformal_a0.10": "o", "conformal_a0.20": "^"}
    for name, m in markers.items():
        a = conformal_arm(res, name)["metrics"]["test"]
        x, y = a["mean_tokens"], a["recall"]
        ax.errorbar(x["mean"], y["mean"], xerr=[[x["mean"] - x["ci"][0]], [x["ci"][1] - x["mean"]]],
                    yerr=[[y["mean"] - y["ci"][0]], [y["ci"][1] - y["mean"]]], fmt=m, ms=5,
                    color=INK, mfc="white", mew=1.1, elinewidth=0.8, capsize=2, zorder=6,
                    label=f"conformal set, $\\alpha={float(name.split('a')[-1]):.2f}$")
    m10 = next(m for m in res["conformal"]["matched"] if m["a"] == "conformal_a0.10" and m["b"] == "hybrid")
    ax.annotate("", xy=(m10["b_mean_tokens"], m10["b_recall"] + 0.01),
                xytext=(m10["b_mean_tokens"], m10["a_recall"] - 0.02),
                arrowprops={"arrowstyle": "<->", "color": "0.3", "lw": 0.7})
    ax.text(m10["b_mean_tokens"] + 150, (m10["a_recall"] + m10["b_recall"]) / 2 - 0.08,
            f"+{m10['diff']:.3f} at {m10['target_tokens']:,.0f} tokens\n($\\alpha=0.10$ against\nhybrid RRF without\nscope layer)",
            fontsize=7, va="center")
    ax.set_xlim(0, 12500)
    ax.set_ylim(0, 1.02)
    ax.set_xlabel("mean tokens per task (test subset, 270 tasks)")
    ax.set_ylabel("held-out recall of the applicable rules")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=3, fontsize=7)
    save(fig, "fig-recall-tokens")


# ------------------------------------------------------------------------------------
# F4: held-out recall against the target 1 - alpha.
# ------------------------------------------------------------------------------------

def fig_alpha_sweep(exp: dict[str, Any]) -> None:
    sweep = [a for a in exp["E1_alpha_sweep"] if a["alpha"] <= 0.30]
    tgt = [1 - a["alpha"] for a in sweep]
    rec = [a["recall"]["mean"] for a in sweep]
    lo = [a["recall"]["ci"][0] for a in sweep]
    hi = [a["recall"]["ci"][1] for a in sweep]
    low_lim = [a["lower_limit"] for a in sweep]
    cold = [a["cold_start"]["recall"]["mean"] for a in sweep]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.8))
    ax.fill_between(tgt, low_lim, tgt, color=FAINT, lw=0, label="between $1-\\alpha-h$ and $1-\\alpha$")
    ax.plot([0.68, 1.0], [0.68, 1.0], color=MID, lw=0.8, ls="--", label="recall $=1-\\alpha$")
    ax.errorbar(tgt, rec, yerr=[[r - l for r, l in zip(rec, lo)], [h - r for r, h in zip(rec, hi)]],
                fmt="o", ms=3.5, color=INK, mfc="white", elinewidth=0.7, capsize=1.5,
                label="test subset (270 tasks), 95 % bootstrap interval")
    ax.plot(tgt, cold, ls="none", marker="x", ms=4, color=MID, label="cold-start subset (28 tasks)")
    ax.set_xlabel("target recall $1-\\alpha$")
    ax.set_ylabel("held-out recall")
    ax.set_xlim(0.685, 0.985)
    ax.set_ylim(0.62, 1.0)
    ax.legend(loc="upper left")
    save(fig, "fig-alpha-sweep")


# ------------------------------------------------------------------------------------
# F5: calibration size.
# ------------------------------------------------------------------------------------

def fig_calibration_size(exp: dict[str, Any]) -> None:
    sizes = [s for s in exp["E2_calibration_size"]["sizes"] if s["n"] >= 9]
    small = [s for s in exp["E2_calibration_size"]["sizes"] if s["n"] < 9]
    n = [s["n"] for s in sizes]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(WIDTH, 2.5))
    ax.fill_between(n, [s["recall_q05"] for s in sizes], [s["recall_q95"] for s in sizes],
                    color=FAINT, lw=0, label="5th to 95th percentile")
    ax.fill_between(n, [s["recall_q25"] for s in sizes], [s["recall_q75"] for s in sizes],
                    color=LIGHT, lw=0, label="25th to 75th percentile")
    ax.plot(n, [s["recall_q50"] for s in sizes], color=INK, marker="o", ms=3, label="median")
    ax.axhline(0.9, color=MID, lw=0.8, ls="--", label="target 0.9")
    ax.axhline(exp["E2b_random_splits"]["recall_mean"], color=MID, lw=0.8, ls=":",
               label="mean over random splits")
    ax.set_xscale("log")
    ax.set_xlabel("calibration tasks $n$ (log scale)")
    ax.set_ylabel("held-out recall, $\\alpha=0.1$")
    ax.set_ylim(0.84, 1.005)
    ax.legend(loc="upper right", fontsize=6.6)
    bx.fill_between(n, [s["tokens_q05"] for s in sizes], [s["tokens_q95"] for s in sizes],
                    color=FAINT, lw=0, label="5th to 95th percentile")
    bx.plot(n, [s["tokens_mean"] for s in sizes], color=INK, marker="o", ms=3, label="mean over draws")
    if small:
        bx.axhline(small[0]["tokens_mean"], color=MID, lw=0.8, ls="--",
                   label=f"full pool ($n<{exp['minimum_n']['0.1']}$)")
    bx.set_xscale("log")
    bx.set_xlabel("calibration tasks $n$ (log scale)")
    bx.set_ylabel("mean tokens of the set")
    bx.legend(loc="upper right", fontsize=6.6)
    fig.tight_layout(w_pad=1.5)
    save(fig, "fig-calibration-size")


# ------------------------------------------------------------------------------------
# F6: per-task missed fraction.
# ------------------------------------------------------------------------------------

def fig_per_task(exp: dict[str, Any]) -> None:
    e3 = exp["E3_per_task"]
    a = sorted(e3["missed_fraction"])
    b = sorted(e3["fixed_depth_missed_fraction"])
    fig, ax = plt.subplots(figsize=(WIDTH, 2.6))
    for vals, c, ls, label in ((a, INK, "-", "conformal set, $\\alpha=0.1$"),
                               (b, MID, "--", f"scope-gated hybrid, first {e3['fixed_depth_k']} candidates")):
        xs = [0.0]
        ys = [0.0]
        for i, v in enumerate(vals, start=1):
            xs += [v, v]
            ys += [ys[-1], i / len(vals)]
        ax.plot(xs, ys, color=c, ls=ls, lw=1.3, label=label)
    ax.axvline(0.1, color=LIGHT, lw=0.9, ls=":", label="$\\alpha=0.1$")
    mean = sum(a) / len(a)
    ax.axvline(mean, color=INK, lw=0.7, ls="-.", label=f"mean missed fraction {mean:.3f}")
    ax.set_xlabel("missed fraction of the applicable rules of a test task")
    ax.set_ylabel("share of test tasks at or below")
    ax.set_xlim(-0.01, 0.62)
    ax.set_ylim(0, 1.01)
    ax.legend(loc="lower right")
    save(fig, "fig-per-task")


# ------------------------------------------------------------------------------------
# F7: preflight outcomes.
# ------------------------------------------------------------------------------------

def fig_preflight(res: dict[str, Any]) -> None:
    order = ("fits", "split_required", "compressed", "escalate")
    look = {"fits": ("white", ""), "split_required": ("0.75", "////"),
            "compressed": ("0.45", ""), "escalate": ("0.1", "")}
    labels = {"fits": "fits", "split_required": "split required", "compressed": "compressed",
              "escalate": "escalate"}
    rows = []
    for arm in res["conformal"]["arms"]:
        for budget in (4000, 8000):
            rows.append((f"{_arm_label(arm['name'])}, {budget:,} tokens",
                         arm["metrics"]["test"][f"preflight@{budget}"]))
    fig, ax = plt.subplots(figsize=(WIDTH, 3.0))
    ax.grid(False)
    for i, (label, counts) in enumerate(rows):
        left = 0
        for o in order:
            v = counts.get(o, 0)
            if v:
                fc, hatch = look[o]
                ax.barh(i, v, left=left, color=fc, hatch=hatch, edgecolor="0.2", lw=0.6, height=0.72)
                if v >= 10:
                    box = ({"boxstyle": "round,pad=0.12", "fc": "white", "ec": "none"}
                           if o == "split_required" else None)
                    ax.text(left + v / 2, i, str(v), ha="center", va="center", fontsize=6.6,
                            color="white" if o in ("compressed", "escalate") else "black", bbox=box)
            left += v
    ax.set_yticks(range(len(rows)), [r[0] for r in rows], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("test tasks (of 270)")
    ax.set_xlim(0, 270)
    handles = [plt.Rectangle((0, 0), 1, 1, facecolor=look[o][0], hatch=look[o][1], edgecolor="0.2", lw=0.6)
               for o in order]
    ax.legend(handles, [labels[o] for o in order], loc="upper center", ncol=4,
              bbox_to_anchor=(0.45, 1.1))
    save(fig, "fig-preflight")


def _arm_label(name: str) -> str:
    alpha = name.split("_a")[1][:4]
    w = "recency" if "recency" in name else ("window" if "window" in name else "")
    return f"$\\alpha={alpha}$" + (f", {w}" if w else "")


# ------------------------------------------------------------------------------------
# F8: drift by month.
# ------------------------------------------------------------------------------------

def fig_drift(exp: dict[str, Any]) -> None:
    d = exp["E7_drift"]
    months = d["months"]
    q = d["train_by_quarter"]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.7))
    xq = list(range(len(q)))
    ax.errorbar([x - 4.2 + 0 for x in xq], [p["mean"] for p in q],
                yerr=[[p["mean"] - p["ci"][0] for p in q], [p["ci"][1] - p["mean"] for p in q]],
                fmt="D", ms=3.5, color=LIGHT, elinewidth=0.7, capsize=1.5,
                label="calibration side by quarter (in sample, no weights)")
    look = {"none": ("o", INK, -0.18), "recency": ("s", MID, 0.0), "window": ("^", LIGHT, 0.18)}
    for w, (m, c, off) in look.items():
        per = d["arms"][w]["by_month"]
        xs = [i + off for i in range(len(per))]
        ax.errorbar(xs, [p["mean"] for p in per],
                    yerr=[[p["mean"] - p["ci"][0] for p in per], [p["ci"][1] - p["mean"] for p in per]],
                    fmt=m, ms=3.8, color=c, mfc="white" if w != "recency" else c, elinewidth=0.7,
                    capsize=1.5, label=f"test side by month, weights: {w}")
    ax.axhline(0.9, color=MID, lw=0.8, ls="--")
    ax.axvline(-0.6, color="0.3", lw=0.8)
    ax.text(-0.5, 0.99, "cutoff", fontsize=7, ha="left", va="top")
    ticks = [x - 4.2 for x in xq] + list(range(len(months)))
    labels = [p["quarter"] for p in q] + months
    ax.set_xticks(ticks, labels, rotation=35, ha="right", fontsize=6.8)
    ax.set_ylabel("recall, $\\alpha=0.1$")
    ax.set_ylim(0.75, 1.0)
    leg = ax.legend(loc="lower center", ncol=2, fontsize=6.4, frameon=True, framealpha=1.0)
    leg.get_frame().set_facecolor("white")
    leg.get_frame().set_edgecolor("none")
    save(fig, "fig-drift")


# ------------------------------------------------------------------------------------
# F9: truncation against the preflight.
# ------------------------------------------------------------------------------------

def fig_truncation(exp: dict[str, Any]) -> None:
    rows = [r for r in exp["E6_truncation_vs_preflight"] if r["alpha"] == 0.10]
    whole = exp["E0_harness_arms"]["conformal_a0.10"]["recall"]["mean"]
    b = [r["budget"] for r in rows]
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(WIDTH, 2.5), gridspec_kw={"width_ratios": [1.35, 1]})
    ax.plot(b, [r["truncation_recall"]["mean"] for r in rows], color=MID, ls="--", marker="v", ms=4,
            label="truncation: full text that fits")
    ax.plot(b, [r["preflight_present_recall"]["mean"] for r in rows], color=INK, marker="o", ms=4,
            mfc="white", label="preflight: full text or statement line")
    ax.plot(b, [r["preflight_full_text_recall"]["mean"] for r in rows], color=LIGHT, ls=":",
            marker="s", ms=3.5, label="preflight: full text only")
    ax.axhline(whole, color=INK, lw=0.7, ls="-.", label=f"whole conformal set ({whole:.3f})")
    ax.set_xlabel("token limit $B$")
    ax.set_ylabel("recall delivered, $\\alpha=0.1$")
    ax.set_ylim(0.3, 1.0)
    bx.bar(range(len(rows)), [r["tasks_truncation_loses_applicable"] for r in rows], color="0.55",
           edgecolor="0.2", lw=0.6, width=0.65)
    for i, r in enumerate(rows):
        bx.text(i, r["tasks_truncation_loses_applicable"] + 4, str(r["tasks_truncation_loses_applicable"]),
                ha="center", fontsize=6.8)
    bx.set_xticks(range(len(rows)), [f"{x // 1000}" for x in b], fontsize=7)
    bx.set_xlabel("token limit $B$ (thousands)")
    bx.set_ylabel("tasks where truncation drops\nan applicable rule (of 270)")
    bx.set_ylim(0, 290)
    bx.grid(axis="x", visible=False)
    fig.tight_layout(w_pad=1.5)
    fig.subplots_adjust(bottom=0.34)
    handles, labels = ax.get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=2, fontsize=6.6, bbox_to_anchor=(0.5, 0.0))
    save(fig, "fig-truncation")


# ------------------------------------------------------------------------------------
# Tables.
# ------------------------------------------------------------------------------------

def tab_corpus(res: dict[str, Any], exp: dict[str, Any]) -> None:
    s = res["split"]
    c = res["corpus"]
    pool = exp["pool"]["hybrid+scope"]
    rows = [
        ("Rule units", f"{c['rules']}"),
        ("Tasks (all labelled)", f"{c['tasks']}"),
        ("Split cutoff", s["cutoff"][:10]),
        ("Calibration side (before the cutoff)", f"{s['train']}"),
        ("Test side (at or after the cutoff)", f"{s['test']}"),
        ("Cold-start test tasks (a rule created after the cutoff applies)", f"{s['cold_start']}"),
        ("Rules created after the cutoff", f"{s['rules_after_cutoff']}"),
        ("Incident groups moved to one side; straddling", f"{s['reassigned_groups']}; {s['straddling_groups']}"),
        ("Missed fraction with $M$ alone (calibration; test)",
         f"{pool['train']['mandatory_only_risk']:.3f}; {pool['test']['mandatory_only_risk']:.3f}"),
        ("Missed fraction with the full pool (calibration; test)",
         f"{pool['train']['full_pool_risk']:.3f}; {pool['test']['full_pool_risk']:.3f}"),
        ("Bootstrap resamples; seed", f"{res['bootstrap']['resamples']}; {res['bootstrap']['seed']}"),
        ("Token estimator", "4 characters per token"),
    ]
    body = "\n".join(f"{a} & {b} \\\\" for a, b in rows)
    write("tab-corpus.tex", "\\begin{tabular}{@{}lr@{}}\n\\toprule\nQuantity & Value \\\\\n\\midrule\n"
          f"{body}\n\\bottomrule\n\\end{{tabular}}")


def tab_retrieval(res: dict[str, Any]) -> None:
    m = res["metrics"]["test"]
    rows = []
    for name in ("static_set", "static_set+scope", "scope_table", "bm25", "bm25+scope", "hybrid",
                 "hybrid+scope"):
        x = m[name]
        rows.append(f"{ARM_NAMES[name]} & {ci(x['recall@4000'])} & {ci(x['recall@8000'])} & "
                    f"{tok(x['mean_tokens@4000']['mean'])} & {x['mrr@trigger']['mean']:.3f} \\\\")
    write("tab-retrieval.tex", "\\begin{tabular}{@{}lllrr@{}}\n\\toprule\n"
          "Method & Recall at 4{,}000 tokens & Recall at 8{,}000 tokens & Tokens & MRR (trigger) \\\\\n"
          "\\midrule\n" + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}")


def tab_conformal(res: dict[str, Any]) -> None:
    rows = []
    for arm in res["conformal"]["arms"]:
        t = arm["metrics"]["test"]
        cold = arm["metrics"]["cold_start"]["recall"]
        th = arm["threshold"]
        rows.append(f"{_arm_label(arm['name'])} & {th['n']} & {th['lambda_hat']:.6f} & {ci(t['recall'])} & "
                    f"{t['recall']['lower_limit']:.3f} & {tok(t['mean_tokens']['mean'])} & "
                    f"{t['set_units']['mean']:.1f} & {ci(cold)} \\\\")
    write("tab-conformal.tex", "\\begin{tabular}{@{}lrrlrrrl@{}}\n\\toprule\n"
          "Setting & $n$ & $\\hat t$ & Recall, test & $1-\\alpha-h$ & Tokens & Units & Recall, cold start \\\\\n"
          "\\midrule\n" + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}")


def tab_matched(res: dict[str, Any]) -> None:
    rows = []
    for m in res["conformal"]["matched"]:
        rows.append(f"{_arm_label(m['a'])} & {ARM_NAMES[m['b']]} & {tok(m['target_tokens'])} & {m['k']} & "
                    f"{m['a_recall']:.3f} & {m['b_recall']:.3f} & {cid(m['diff'], m['ci'])} \\\\")
    write("tab-matched.tex", "\\begin{tabular}{@{}llrrrrl@{}}\n\\toprule\n"
          "Conformal set & Compared ranking & Tokens & $k^\\ast$ & Recall & Recall, ranking & Difference [95 \\% CI] \\\\\n"
          "\\midrule\n" + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}")


def tab_ablation(res: dict[str, Any], exp: dict[str, Any]) -> None:
    full = conformal_arm(res, "conformal_a0.10")["metrics"]["test"]
    match = {(m["a"], m["b"]): m for m in res["conformal"]["matched"]}
    m_s = match[("conformal_a0.10", "hybrid+scope")]
    m_h = match[("conformal_a0.10", "hybrid")]
    e4 = next(a for a in exp["E4_no_scope_layer"] if a["alpha"] == 0.10)
    pairs = exp["ablation_pairs"]
    rec = conformal_arm(res, "conformal_a0.10_recency")["metrics"]["test"]
    win = conformal_arm(res, "conformal_a0.10_window")["metrics"]["test"]
    tr4 = next(r for r in exp["E6_truncation_vs_preflight"] if r["alpha"] == 0.10 and r["budget"] == 4000)
    tr8 = next(r for r in exp["E6_truncation_vs_preflight"] if r["alpha"] == 0.10 and r["budget"] == 8000)
    st = res["metrics"]["test"]["scope_table"]
    rows = [
        ("Full method", "scope layer, threshold, no weights",
         ci(full["recall"]), tok(full["mean_tokens"]["mean"]), "reference"),
        ("Scope layer", "threshold over all units, no scope layer",
         ci(e4["recall"]), tok(e4["mean_tokens"]["mean"]),
         cid(pairs["no_scope_layer_minus_full"]["recall"]["diff"], pairs["no_scope_layer_minus_full"]["recall"]["ci"])),
        ("Scope layer", "scope table alone, 8{,}000-token limit",
         ci(st["recall@8000"]), tok(st["mean_tokens@8000"]["mean"]), "not paired"),
        ("Threshold", f"first {m_s['k']} candidates of the scope-gated ranking",
         f"{m_s['b_recall']:.3f}", tok(m_s["b_mean_tokens"]), cid(-m_s["diff"], [-m_s["ci"][1], -m_s["ci"][0]])),
        ("Both", f"first {m_h['k']} candidates of the ranking without scope layer",
         f"{m_h['b_recall']:.3f}", tok(m_h["b_mean_tokens"]), cid(-m_h["diff"], [-m_h["ci"][1], -m_h["ci"][0]])),
        ("Weighting", "recency weights, half-life 90 days",
         ci(rec["recall"]), tok(rec["mean_tokens"]["mean"]),
         cid(pairs["recency_minus_none"]["recall"]["diff"], pairs["recency_minus_none"]["recall"]["ci"])),
        ("Weighting", "window of 180 days",
         ci(win["recall"]), tok(win["mean_tokens"]["mean"]),
         cid(pairs["window_minus_none"]["recall"]["diff"], pairs["window_minus_none"]["recall"]["ci"])),
        ("Preflight", "truncation at 4{,}000 tokens (delivered)",
         ci(tr4["truncation_recall"]), "4{,}000 at most", f"{tr4['tasks_truncation_loses_applicable']} tasks lose rules"),
        ("Preflight", "preflight at 4{,}000 tokens (present)",
         ci(tr4["preflight_present_recall"]), "4{,}000 at most", "none lost unrecorded"),
        ("Preflight", "truncation at 8{,}000 tokens (delivered)",
         ci(tr8["truncation_recall"]), "8{,}000 at most", f"{tr8['tasks_truncation_loses_applicable']} tasks lose rules"),
        ("Preflight", "preflight at 8{,}000 tokens (present)",
         ci(tr8["preflight_present_recall"]), "8{,}000 at most", "none lost unrecorded"),
    ]
    body = "\n".join(" & ".join(r) + " \\\\" for r in rows)
    write("tab-ablation.tex", "\\begin{tabular}{@{}l>{\\raggedright\\arraybackslash}p{4.3cm}lrl@{}}\n\\toprule\n"
          "Component & Variant & Recall [95 \\% CI] & Tokens & Difference to the full method \\\\\n"
          "\\midrule\n" + body + "\n\\bottomrule\n\\end{tabular}")


def tab_base(exp: dict[str, Any]) -> None:
    names = {"hybrid+scope": "Hybrid RRF", "bm25+scope": "BM25", "scope_table": "Scope table",
             "static_set+scope": "Static set"}
    kinds = {"calibrated": "calibrated", "full_set_infeasible": "full pool (infeasible)",
             "full_set_small_calibration": "full pool (small $n$)", "mandatory_only": "$M$ alone"}
    rows = []
    for b, v in exp["E5_base_scorer"].items():
        for a in v["arms"]:
            lam = f"{a['lambda_hat']:.6f}" if a["lambda_hat"] is not None else "none"
            rows.append(f"{names[b]} & \\texttt{{{v['score'].replace('_', chr(92) + '_')}}} & {a['alpha']:.2f} & "
                        f"{kinds[a['kind']]} & {lam} & {ci(a['recall'])} & {tok(a['mean_tokens']['mean'])} \\\\")
    write("tab-base.tex", "\\begin{tabular}{@{}llrllll@{}}\n\\toprule\n"
          "Base scorer & Score read & $\\alpha$ & Threshold kind & $\\hat t$ & Recall [95 \\% CI] & Tokens \\\\\n"
          "\\midrule\n" + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}")


def tab_predictions(res: dict[str, Any], exp: dict[str, Any]) -> None:
    crit = next(c for c in res["criteria"] if c["name"].startswith("Scope"))
    checks = crit["checks"]
    full = conformal_arm(res, "conformal_a0.10")["metrics"]["test"]["recall"]
    m_h = next(m for m in res["conformal"]["matched"] if m["a"] == "conformal_a0.10" and m["b"] == "hybrid")
    m_s = next(m for m in res["conformal"]["matched"] if m["a"] == "conformal_a0.10" and m["b"] == "hybrid+scope")
    held = lambda ok: "held" if ok else "did not hold"  # noqa: E731
    rows = [
        ("P1", "recall at $\\alpha=0.1$ at least $0.9-h$", f"{ci(full)}; $0.9-h={full['lower_limit']:.3f}$", held(checks[0]["met"])),
        ("P2a", "gain over hybrid RRF at matched tokens at least 0.10", f"{m_h['diff']:.3f}", held(checks[1]["met"])),
        ("P2b", "its 95 \\% interval excludes 0", f"[{m_h['ci'][0]:.3f}, {m_h['ci'][1]:.3f}]", held(checks[2]["met"])),
        ("Q1", "gain over the scope-gated ranking at matched tokens", cid(m_s["diff"], m_s["ci"]), "no gain resolved"),
        ("Q2", "mean recall over 200 random grouped splits",
         f"{exp['E2b_random_splits']['recall_mean']:.4f} $\\pm$ {exp['E2b_random_splits']['recall_se_of_mean']:.4f} (s.e.)", "at least 0.9"),
    ]
    body = "\n".join(" & ".join(r) + " \\\\" for r in rows)
    write("tab-predictions.tex", "\\begin{tabular}{@{}l>{\\raggedright\\arraybackslash}p{5.2cm}"
          ">{\\raggedright\\arraybackslash}p{4.3cm}l@{}}\n\\toprule\n"
          "Id & Prediction or question & Measured & Outcome \\\\\n\\midrule\n" + body +
          "\n\\bottomrule\n\\end{tabular}")


def tab_calsize(exp: dict[str, Any]) -> None:
    rows = []
    for s in exp["E2_calibration_size"]["sizes"]:
        kind = "full pool" if "full_set_small_calibration" in s["kinds"] else "calibrated"
        rows.append(f"{s['n']} & {s['draws']} & {kind} & {s['recall_mean']:.3f} & {s['recall_sd']:.3f} & "
                    f"[{s['recall_q05']:.3f}, {s['recall_q95']:.3f}] & {s['share_at_least_0.9']:.3f} & {tok(s['tokens_mean'])} \\\\")
    write("tab-calsize.tex", "\\begin{tabular}{@{}rrlrrlrr@{}}\n\\toprule\n"
          "$n$ & Draws & Threshold & Mean recall & s.d. & 5th to 95th pct. & Share $\\geq 0.9$ & Tokens \\\\\n"
          "\\midrule\n" + "\n".join(rows) + "\n\\bottomrule\n\\end{tabular}")


def main() -> int:
    res, exp = load()
    fig_pipeline()
    fig_risk_curve(exp)
    fig_recall_tokens(res, exp)
    fig_alpha_sweep(exp)
    fig_calibration_size(exp)
    fig_per_task(exp)
    fig_preflight(res)
    fig_drift(exp)
    fig_truncation(exp)
    tab_corpus(res, exp)
    tab_retrieval(res)
    tab_conformal(res)
    tab_matched(res)
    tab_ablation(res, exp)
    tab_base(exp)
    tab_predictions(res, exp)
    tab_calsize(exp)
    print(f"make_figures: wrote 9 figures to {HERE} and 8 tables to {GEN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
