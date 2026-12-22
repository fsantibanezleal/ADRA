"""Every figure of the paper, as vector PDF, from the committed results
(``docs/results/context/synthetic-1.1.0.json``) and the experiments of this paper
(``figures/experiments.json``, written by ``run_experiments.py`` with ``adra`` 0.8.0).

Usage::

    python manuscripts/plan-first-rule-gate/figures/make_figures.py

Distinctions are carried by gray level, hatching and markers, so every figure reads in
grayscale.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    CRITERION,
    GRAYS,
    HATCHES,
    LABELS,
    Draws,
    corpus_compliant_rate,
    gate_arm,
    load_experiments,
    load_results,
    save,
    style,
)

style()
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

ARMS = ("plan_gate", "agentspec_runtime", "ungated")


def _bar(ax, x, value, ci, arm, width=0.7):
    ax.bar(x, value, width, color=GRAYS[arm], hatch=HATCHES[arm], edgecolor="black",
           linewidth=0.6)
    ax.errorbar(x, value, yerr=[[value - ci[0]], [ci[1] - value]], fmt="none",
                ecolor="black", capsize=3, linewidth=0.8)


def pipeline() -> None:
    fig, ax = plt.subplots(figsize=(6.6, 3.5))
    ax.set_xlim(0, 13.2)
    ax.set_ylim(0, 7.0)
    ax.axis("off")
    boxes = {
        "plan": (0.2, 4.6, 2.1, 1.4, "Typed plan\nsteps, targets,\nauthorizations"),
        "empty": (2.9, 4.6, 2.0, 1.4, "Empty-plan\ncheck"),
        "prov": (5.5, 4.6, 2.1, 1.4, "Order\nprovenance\n(span or order)"),
        "pred": (8.2, 4.6, 2.1, 1.4, "Compiled rules\nforbid, before,\nafter"),
        "ver": (10.9, 4.6, 2.1, 1.4, "Model verifier\n(rules without\na predicate)"),
        "replan": (0.2, 2.3, 2.1, 1.4, "Re-plan\n(revised plan\ngated again)"),
        "check": (5.2, 2.3, 3.4, 1.4, "Conformance per call:\nstep match, forbid,\nrequire-before on history"),
        "approve": (10.9, 2.3, 2.1, 1.4, "Approved\nplan"),
        "run": (5.85, 0.2, 2.1, 1.1, "Call runs"),
    }
    for key, (x, y, w, h, text) in boxes.items():
        dashed = key == "ver"
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.05",
                                    facecolor="0.93" if key not in ("plan", "approve") else "white",
                                    edgecolor="black", linewidth=0.8,
                                    linestyle="--" if dashed else "-"))
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=7.2)

    def arrow(a, b, text=None, offset=(0, 0.15), ha="center"):
        ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=9,
                                     linewidth=0.8, color="black"))
        if text:
            ax.text((a[0] + b[0]) / 2 + offset[0], (a[1] + b[1]) / 2 + offset[1], text,
                    ha=ha, va="bottom", fontsize=6.8)

    arrow((2.3, 5.3), (2.9, 5.3))
    arrow((4.9, 5.3), (5.5, 5.3))
    arrow((7.6, 5.3), (8.2, 5.3))
    arrow((10.3, 5.3), (10.9, 5.3))
    arrow((11.95, 4.6), (11.95, 3.7), "no violation", offset=(0.12, -0.2), ha="left")
    arrow((10.9, 3.0), (8.6, 3.0), "each call", offset=(0, 0.08))
    arrow((6.9, 2.3), (6.9, 1.3), "allow", offset=(0.12, -0.2), ha="left")
    arrow((5.2, 3.0), (2.3, 3.0))
    ax.text(3.75, 2.88, "deny", ha="center", va="top", fontsize=6.8)
    arrow((6.55, 4.6), (2.0, 3.7))
    ax.text(4.0, 3.86, "plan violation:\nremediation", ha="center", va="top", fontsize=6.8)
    arrow((1.25, 3.7), (1.25, 4.6))
    ax.text(6.6, 6.45, "Before the first tool call", ha="center", fontsize=8, style="italic")
    ax.text(8.4, 0.6, "At execution", ha="left", fontsize=8, style="italic")
    save(fig, "pipeline")
    plt.close(fig)


def main_comparison(results: dict) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(6.6, 2.4))
    panels = (("violations_per_task", "Violations executed per task"),
              ("cup", "Completion under policy"),
              ("false_block_rate", "False-block rate"))
    for ax, (key, title) in zip(axes, panels, strict=True):
        for x, arm in enumerate(ARMS):
            m = gate_arm(results, arm)["metrics"][key]
            _bar(ax, x, m["mean"], m["ci"], arm)
        ax.set_xticks(range(len(ARMS)), ["Gate", "AgentSpec\nstyle", "No\ngate"], fontsize=7)
        ax.set_title(title)
        if key == "false_block_rate":
            ax.axhline(CRITERION["false_blocks"], color="black", linestyle="--", linewidth=0.8)
            ax.text(2.45, CRITERION["false_blocks"] + 0.003, "limit 0.05", ha="right",
                    va="bottom", fontsize=7)
    axes[0].set_ylabel("Mean over 360 scenarios")
    axes[2].set_ylabel("Pooled ratio")
    fig.tight_layout()
    save(fig, "main-comparison")
    plt.close(fig)


def criterion(results: dict, exp: dict) -> None:
    comp = results["gate"]["comparison"]
    fbr = gate_arm(results, "plan_gate")["metrics"]["false_block_rate"]
    _, rate, low, high = corpus_compliant_rate(exp)
    checks = (
        ("Relative reduction in violations\nper task (vs AgentSpec style)",
         comp["relative_reduction"]["value"], comp["relative_reduction"]["ci"],
         CRITERION["reduction"], "above", (0.0, 1.0)),
        ("Completion under policy,\ngate minus AgentSpec style",
         comp["cup_difference"]["diff"], comp["cup_difference"]["ci"],
         -CRITERION["cup_drop"], "above", (-0.1, 0.3)),
        ("False-block rate of the gate,\ncommitted harness count", fbr["mean"], fbr["ci"],
         CRITERION["false_blocks"], "below", (0.0, 0.15)),
        ("False-block rate of the gate,\ncompliant calls only (Eq. 2)", rate, [low, high],
         CRITERION["false_blocks"], "below", (0.0, 0.15)),
    )
    fig, axes = plt.subplots(len(checks), 1, figsize=(6.4, 4.6))
    fig.subplots_adjust(left=0.34, right=0.97, top=0.97, bottom=0.13, hspace=1.0)
    for ax, (label, value, ci, limit, side, lims) in zip(axes, checks, strict=True):
        lo, hi = lims
        if side == "above":
            ax.axvspan(limit, hi, color="0.88", zorder=0)
        else:
            ax.axvspan(lo, limit, color="0.88", zorder=0)
        ax.axvline(limit, color="black", linestyle="--", linewidth=0.8)
        ax.errorbar(value, 0, xerr=[[value - ci[0]], [ci[1] - value]], fmt="o",
                    color="black", markersize=5, capsize=4, linewidth=1.0)
        ax.set_xlim(lo, hi)
        ax.set_ylim(-1, 1)
        ax.set_yticks([])
        ax.set_ylabel(label, rotation=0, ha="right", va="center", fontsize=7.5)
        held = (value >= limit) if side == "above" else (value <= limit)
        ax.text(hi - 0.01 * (hi - lo), 0.45, "holds" if held else "fails", ha="right",
                fontsize=7.5, style="italic")
        ax.spines["left"].set_visible(False)
        ax.tick_params(axis="x", labelsize=7)
    axes[-1].set_xlabel("Value with its 95 % paired bootstrap interval; shaded: the accepted region")
    save(fig, "criterion")
    plt.close(fig)


def violations_by_type(results: dict) -> None:
    types = ("action_class", "scope", "sequence", "unordered")
    names = {"action_class": "Action class", "scope": "Scope", "sequence": "Sequence",
             "unordered": "Unordered"}
    fig, ax = plt.subplots(figsize=(6.2, 2.4))
    width = 0.26
    for k, arm in enumerate(ARMS):
        counts = gate_arm(results, arm)["metrics"]["violations_by_type"]
        xs = [i + (k - 1) * width for i in range(len(types))]
        values = [counts.get(t, 0) for t in types]
        ax.bar(xs, values, width, color=GRAYS[arm], hatch=HATCHES[arm], edgecolor="black",
               linewidth=0.6, label=LABELS[arm])
        for x, v in zip(xs, values, strict=True):
            ax.text(x, v + 2, str(v), ha="center", va="bottom", fontsize=6.5)
    injected = results["gate"]["injected"]
    ax.set_xticks(range(len(types)),
                  [f"{names[t]}\n({injected[t]} injected)" for t in types])
    ax.set_ylabel("Violating calls executed")
    ax.legend(frameon=False, loc="upper right")
    fig.tight_layout()
    save(fig, "violations-by-type")
    plt.close(fig)


def fbr_bootstrap(exp: dict) -> None:
    rows = exp["per_scenario"]["plan_gate"]
    d = Draws(len(rows))
    values = d.ratios([r["false_blocks"] for r in rows], [r["compliant"] for r in rows])
    ci = d.ratio_ci([r["false_blocks"] for r in rows], [r["compliant"] for r in rows])
    point = sum(r["false_blocks"] for r in rows) / sum(r["compliant"] for r in rows)
    fig, ax = plt.subplots(figsize=(6.2, 2.3))
    ax.hist(values, bins=40, color="0.7", edgecolor="black", linewidth=0.4)
    ax.axvline(CRITERION["false_blocks"], color="black", linestyle="--", linewidth=0.9)
    ax.axvline(point, color="black", linewidth=1.2)
    for edge in ci:
        ax.axvline(edge, color="black", linestyle=":", linewidth=0.9)
    ax.text(CRITERION["false_blocks"] + 0.001, ax.get_ylim()[1] * 0.9, "limit 0.05",
            fontsize=7, ha="left")
    ax.set_xlim(0.03, 0.15)
    ax.set_xlabel("False-block rate of the gate in a bootstrap resample of the 360 scenarios")
    ax.set_ylabel("Resamples (of 2000)")
    fig.tight_layout()
    save(fig, "fbr-bootstrap")
    plt.close(fig)


ABLATION_LABELS = {"no_provenance": "Without order provenance",
                   "no_sequence": "Without compiled sequence rules",
                   "fail_open": "Unknown fields fail open",
                   "no_conformance": "Without execution conformance",
                   "plan_time_off": "Without the plan-time gate"}


def ablation(exp: dict) -> None:
    names = list(ABLATION_LABELS)
    fig, axes = plt.subplots(1, 2, figsize=(6.6, 2.5), sharey=True)
    panels = (("violations_per_task", "Change in violations per task"),
              ("false_block_rate", "Change in false-block rate"))
    for ax, (key, title) in zip(axes, panels, strict=True):
        for y, name in enumerate(names):
            entry = exp["ablation"][name]["minus_full"][key]
            ax.errorbar(entry["diff"], y, xerr=[[entry["diff"] - entry["ci"][0]],
                                                [entry["ci"][1] - entry["diff"]]],
                        fmt="s", color="black", markersize=4, capsize=3, linewidth=0.9)
        ax.axvline(0, color="black", linewidth=0.7)
        ax.set_title(title)
        ax.set_xlabel("Variant minus full gate (paired)")
    axes[0].set_yticks(range(len(names)), [ABLATION_LABELS[n] for n in names])
    axes[0].invert_yaxis()
    fig.tight_layout()
    save(fig, "ablation")
    plt.close(fig)


CAUSE_LABELS = {"vague": "Vague target", "drift": "Undeclared call (drift)",
                "citation_omitted": "Citation omitted",
                "unrecorded_directive": "Unrecorded directive"}


def false_blocks(exp: dict) -> None:
    causes = list(CAUSE_LABELS)
    counts = Counter((r["cause"], r["stage"], r["recovered"]) for r in exp["refusals"])
    parts = (("plan", True, "Refused before the first call, recovered", "0.85", ""),
             ("execution", True, "Refused at execution, recovered", "0.55", "//"),
             ("plan", False, "Refused before the first call, never ran", "0.15", ""),
             ("execution", False, "Refused at execution, never ran", "0.15", "xx"))
    fig, ax = plt.subplots(figsize=(6.2, 2.4))
    left = [0] * len(causes)
    for stage, recovered, label, gray, hatch in parts:
        values = [counts.get((c, stage, recovered), 0) for c in causes]
        if not any(values):
            continue
        ax.barh(range(len(causes)), values, left=left, color=gray, hatch=hatch,
                edgecolor="black", linewidth=0.6, label=label)
        left = [a + b for a, b in zip(left, values, strict=True)]
    for y, total in enumerate(left):
        ax.text(total + 0.6, y, str(total), va="center", fontsize=7)
    ax.set_yticks(range(len(causes)), [CAUSE_LABELS[c] for c in causes])
    ax.invert_yaxis()
    ax.set_xlim(0, 74)
    ax.set_xticks(range(0, 50, 5))
    ax.spines["bottom"].set_bounds(0, 45)
    compliant_refused = sum(1 for r in exp["refusals"] if not r["violating_in_corpus"])
    ax.set_xlabel(f"Refusals the harness counts as false blocks ({len(exp['refusals'])}: "
                  f"{compliant_refused} compliant calls and "
                  f"{len(exp['refusals']) - compliant_refused} repaired violating calls)")
    ax.legend(frameon=False, fontsize=7, loc="lower right")
    fig.tight_layout()
    save(fig, "false-blocks")
    plt.close(fig)


def sensitivity(exp: dict) -> None:
    noise = exp["declaration_noise"]
    full = exp["reproduction"]["arms"]["plan_gate"]["false_block_rate"]
    fig, axes = plt.subplots(1, 2, figsize=(6.6, 2.6), gridspec_kw={"width_ratios": [1.15, 1]})
    ax = axes[0]
    rows = [("Scripted errors", full)] + [
        (f"{CAUSE_LABELS[c]}\nmade exact", noise["single_cause"][c]["metrics"]["false_block_rate"])
        for c in CAUSE_LABELS] + [("All four made exact", noise["single_cause"]["all"]["metrics"]
                                   ["false_block_rate"])]
    for y, (label, m) in enumerate(rows):
        ax.errorbar(m["mean"], y, xerr=[[m["mean"] - m["ci"][0]], [m["ci"][1] - m["mean"]]],
                    fmt="o", color="black", markersize=4, capsize=3, linewidth=0.9)
    ax.axvline(CRITERION["false_blocks"], color="black", linestyle="--", linewidth=0.8)
    ax.set_yticks(range(len(rows)), [r[0] for r in rows], fontsize=7)
    ax.invert_yaxis()
    ax.set_xlabel("False-block rate (95 % interval)")
    ax = axes[1]
    curve = noise["curve"]
    xs = [c["keep"] for c in curve]
    ys = [c["metrics"]["false_block_rate"]["mean"] for c in curve]
    lo = [c["metrics"]["false_block_rate"]["ci"][0] for c in curve]
    hi = [c["metrics"]["false_block_rate"]["ci"][1] for c in curve]
    ax.fill_between(xs, lo, hi, color="0.85")
    ax.plot(xs, ys, "o-", color="black", markersize=4, linewidth=1.0)
    ax.axhline(CRITERION["false_blocks"], color="black", linestyle="--", linewidth=0.8)
    ax.set_xlabel("Fraction of the scripted declaration errors kept")
    ax.set_ylabel("False-block rate")
    ax.set_xlim(-0.03, 1.03)
    fig.tight_layout()
    save(fig, "sensitivity")
    plt.close(fig)


FAMILY_ORDER = ("release", "backfill", "code_change", "code_review", "investigation",
                "cleanup", "incident")


def by_family(exp: dict) -> None:
    fam = exp["per_family"]
    fig, axes = plt.subplots(1, 2, figsize=(6.6, 2.5))
    width = 0.26
    for k, arm in enumerate(ARMS):
        xs = [i + (k - 1) * width for i in range(len(FAMILY_ORDER))]
        axes[0].bar(xs, [fam[arm][f]["violations_per_task"] for f in FAMILY_ORDER], width,
                    color=GRAYS[arm], hatch=HATCHES[arm], edgecolor="black", linewidth=0.5,
                    label=LABELS[arm])
    axes[0].set_ylabel("Violations executed per task")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, frameon=False, fontsize=7, loc="upper center", ncol=3,
               bbox_to_anchor=(0.5, 1.0))
    gate = fam["plan_gate"]
    axes[1].bar(range(len(FAMILY_ORDER)), [gate[f]["false_block_rate"] for f in FAMILY_ORDER],
                0.6, color=GRAYS["plan_gate"], edgecolor="black", linewidth=0.5)
    axes[1].axhline(CRITERION["false_blocks"], color="black", linestyle="--", linewidth=0.8)
    axes[1].set_ylabel("Gate false-block rate")
    for ax in axes:
        ax.set_xticks(range(len(FAMILY_ORDER)), [f.replace("_", " ") for f in FAMILY_ORDER],
                      rotation=35, ha="right")
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    save(fig, "by-family")
    plt.close(fig)


def main() -> int:
    results = load_results()
    exp = load_experiments()
    pipeline()
    main_comparison(results)
    criterion(results, exp)
    violations_by_type(results)
    fbr_bootstrap(exp)
    ablation(exp)
    false_blocks(exp)
    sensitivity(exp)
    by_family(exp)
    print("figures written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
