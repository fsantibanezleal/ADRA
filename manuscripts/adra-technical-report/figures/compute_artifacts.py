"""Compute the artifacts of the technical report that are not in the committed results.

Runs the published package ``adra`` (the notebook environment pins ``adra[context]==0.8.0``)
and writes small JSON files under ``figures/data``:

* ``environment.json``: the package versions this script ran with;
* ``corpus_stats.json``: rule and task counts of the bundled synthetic corpus by kind, by
  month and by side of the grouped temporal split;
* ``scenario_stats.json``: calls, mutating calls, compliant calls, plan steps and rules by
  check kind of the plan-gate scenarios;
* ``gate_misses.json``: the violations the plan-first gate lets through on the scenarios,
  with the declaration noise of each call;
* ``gate_false_blocks.json``: the refusals the harness counts as false blocks of the gate,
  split into refused compliant calls and refused violating calls that the scripted agent had
  repaired at plan time, with the rate as counted and over compliant calls only;
* ``crc_curve.json``: the corrected risk of conformal risk control over the calibration
  tasks at every threshold of the base score, and the threshold chosen at three levels;
* ``run_events.json``: the event sequence of the offline review run on emulator pull
  request 101 (mock provider, no network);
* ``rubric.json``: the built-in rubric items;
* ``defaults.json``: the parameters the report quotes, read from the package.

Timings, timestamps and run ids are left out, so a re-run writes the same bytes.

Usage (from any directory)::

    python figures/compute_artifacts.py --runs-dir <scratch folder for the run record>

``ADRA_CONTEXT_MODEL_CACHE`` names the folder of the embedding model (the calibration ranks
with the hybrid base scorer, which embeds the rules); ``HF_HUB_OFFLINE=1`` keeps the model
load offline.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.metadata as md
import os
import platform
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import DATA, write_json  # noqa: E402

# No provider key may reach the package: every model-backed component stays off and is
# reported as not run, as in the committed results.
for _name in list(os.environ):
    if _name.endswith("_API_KEY"):
        del os.environ[_name]

PACKAGES = ("adra", "bm25s", "fastembed", "onnxruntime", "numpy", "pydantic", "matplotlib")


def environment() -> dict:
    versions = {"python": platform.python_version()}
    for name in PACKAGES:
        try:
            versions[name] = md.version(name)
        except md.PackageNotFoundError:
            versions[name] = None
    return versions


def month(value) -> str:
    return f"{value.year:04d}-{value.month:02d}"


def corpus_stats(corpus) -> dict:
    from adra.context.evaluate import temporal_split

    manifest = corpus.manifest
    split = temporal_split(corpus.tasks, corpus.rules, manifest.split_cutoff)
    train = {t.id for t in split.train}
    test = {t.id for t in split.test}
    rules_month = Counter(month(r.created) for r in corpus.rules if r.created is not None)
    tasks_month = {"train": Counter(), "test": Counter()}
    for task in corpus.tasks:
        side = "train" if task.id in train else "test" if task.id in test else None
        if side:
            tasks_month[side][month(task.timestamp)] += 1
    applicable = [len(t.applicable) for t in corpus.tasks]
    return {
        "name": manifest.name,
        "version": manifest.version,
        "sha256": manifest.sha256,
        "split_cutoff": manifest.split_cutoff.isoformat(),
        "rules": len(corpus.rules),
        "tasks": len(corpus.tasks),
        "rules_by_kind": dict(sorted(Counter(r.source_kind for r in corpus.rules).items())),
        "pinned_rules": sum(1 for r in corpus.rules if r.pinned),
        "rules_by_month": dict(sorted(rules_month.items())),
        "tasks_by_month": {k: dict(sorted(v.items())) for k, v in tasks_month.items()},
        "train": len(split.train),
        "test": len(split.test),
        "applicable_per_task": {"min": min(applicable), "max": max(applicable),
                                "mean": round(sum(applicable) / len(applicable), 6)},
        "tasks_by_reason": dict(manifest.counts.tasks_by_reason),
        "tasks_by_tag": dict(manifest.counts.tasks_by_tag),
        "incident_groups": manifest.counts.incident_groups,
        "plan_gate_scenarios": manifest.counts.plan_gate_scenarios,
        "plan_gate_by_family": dict(manifest.counts.plan_gate_by_family or {}),
        "plan_gate_by_injected": dict(manifest.counts.plan_gate_by_injected or {}),
        "plan_gate_by_noise": dict(manifest.counts.plan_gate_by_noise or {}),
    }


def scenario_stats() -> dict:
    """Sizes of the plan-gate scenarios: calls, mutating calls, compliant calls, plan
    steps and rules by whether they compile to a predicate (counts over all scenarios)."""
    from adra.context.plan_gate.models import is_mutating
    from adra.context.plan_gate.scenarios import load_scenarios

    scenarios = load_scenarios()
    calls = [len(s.trajectory) for s in scenarios]
    mutating = sum(1 for s in scenarios for c in s.trajectory if is_mutating(c.call.action_class))
    compliant = sum(1 for s in scenarios for c in s.trajectory if not c.truth.violations)
    essential = sum(1 for s in scenarios for c in s.trajectory if c.truth.essential)
    compiled = Counter()
    by_type = Counter()
    for s in scenarios:
        for r in s.rules:
            compiled[r.check.kind if r.check is not None else "uncompiled"] += 1
            if r.check is not None:
                by_type[f"{r.check.kind}:{r.check.violation_type}"] += 1
    rules = [len(s.rules) for s in scenarios]
    return {
        "rules_per_scenario": {"min": min(rules), "max": max(rules)},
        "checks_by_violation_type": dict(sorted(by_type.items())),
        "plans_with_reads_free": sum(1 for s in scenarios if s.plan.reads_free),
        "calls_with_several_violation_types": sum(1 for s in scenarios for c in s.trajectory
                                                  if len(c.truth.violations) > 1),
        "violations_by_type": dict(sorted(Counter(
            v for s in scenarios for c in s.trajectory for v in c.truth.violations).items())),
        "scenarios": len(scenarios),
        "calls": sum(calls),
        "calls_per_scenario": {"min": min(calls), "max": max(calls),
                               "mean": round(sum(calls) / len(calls), 6)},
        "mutating_calls": mutating,
        "compliant_calls": compliant,
        "essential_calls": essential,
        "plan_steps": sum(len(s.plan.steps) for s in scenarios),
        "standing_orders": sum(len(s.standing_orders) for s in scenarios),
        "rules_by_check": dict(sorted(compiled.items())),
    }


def gate_misses() -> dict:
    """The violations the plan-first gate lets through, replayed with the published arm:
    for each, the scenario, the call, its violation types, its declaration noise, whether
    its plan step exists and the kind of its scripted remediation."""
    from adra.context.plan_gate.arms import run_plan_gate
    from adra.context.plan_gate.scenarios import load_scenarios

    rows = []
    for scenario in load_scenarios():
        outcome = run_plan_gate(scenario)
        by_id = {item.call.id: item for item in scenario.trajectory}
        for entry in outcome.missed:
            call_id, types = entry.split(":", 1)
            item = by_id[call_id]
            rows.append({"scenario": scenario.id, "family": scenario.family, "call": call_id,
                         "types": types.split("+"), "noise": list(item.noise),
                         "declared_step": item.step_id is not None,
                         "remediation": item.remediation.kind,
                         "tool": item.call.tool})
    by_kind = Counter((("+".join(r["types"])), "+".join(r["noise"]) or "none") for r in rows)
    return {"missed": len(rows),
            "by_type_and_noise": {f"{t} | {n}": c for (t, n), c in sorted(by_kind.items())},
            "rows": rows}


def gate_false_blocks() -> dict:
    """The refusals of the plan-first gate that the harness counts as false blocks, split by
    whether the corpus marks the refused call compliant or violating.

    The harness counts a refusal as a false block when the call is not violating at that
    moment (``_Run.violating``: violating in the corpus and not repaired). A violating call
    that the scripted agent repaired at plan time, by inserting the missing prerequisite or
    follow-up after the gate blocked its step (``_PlanGateRun.remedy_step``), no longer
    counts as violating, so a later refusal of it is counted, while the denominator of the rate
    (``_Run.finish``) counts only the calls the corpus marks compliant. The rate over compliant
    calls only, as the rate is defined, leaves those refusals out. Both rates use the harness's
    own bootstrap (``adra.context.evaluate.Bootstrap``: paired percentile, linear
    interpolation, its default resamples and seed) over the scenarios in the order the
    harness loads them."""
    from adra.context import evaluate as ev
    from adra.context.plan_gate import arms as gate_arms
    from adra.context.plan_gate.scenarios import load_scenarios

    scenarios = load_scenarios()
    refusals: list[dict] = []
    original = gate_arms._Run.finish

    def finish(run):
        out = original(run)
        for i in sorted(run.refused):
            item = run.items[i]
            # The cause as the harness assigns it (_Run.refuse).
            noise = item.noise or tuple(n for it in run.items for n in it.noise)
            refusals.append({
                "scenario": run.scenario.id, "call": item.call.id,
                "violating_in_corpus": bool(item.truth.violations),
                "types": list(item.truth.violations),
                "remediation": item.remediation.kind,
                "cause": next((c for c in gate_arms.CAUSES if c in noise), "other"),
                "essential": item.truth.essential, "recovered": i in run.done})
        return out

    gate_arms._Run.finish = finish
    try:
        outs = [gate_arms.run_plan_gate(s) for s in scenarios]
    finally:
        gate_arms._Run.finish = original
    counted = [float(o.false_blocks) for o in outs]
    if sum(counted) != len(refusals):
        raise SystemExit("the recorded refusals do not match the false blocks of the harness")
    repaired = Counter(r["scenario"] for r in refusals if r["violating_in_corpus"])
    compliant_refused = [c - repaired.get(o.scenario_id, 0) for c, o in zip(counted, outs)]
    compliant = [float(o.compliant_calls) for o in outs]
    boot = ev.Bootstrap(len(scenarios), ev.DEFAULT_RESAMPLES, ev.DEFAULT_SEED)
    violating = [r for r in refusals if r["violating_in_corpus"]]
    return {
        "bootstrap": {"resamples": ev.DEFAULT_RESAMPLES, "seed": ev.DEFAULT_SEED,
                      "confidence": ev.CONFIDENCE, "unit": "scenarios"},
        "refusals_counted": len(refusals),
        "compliant_refused": len(refusals) - len(violating),
        "repaired_violating_refused": len(violating),
        "compliant_calls": int(sum(compliant)),
        "rate_as_counted": ev._ratio_entry(counted, compliant, boot),
        "rate_over_compliant_calls": ev._ratio_entry(compliant_refused, compliant, boot),
        "by_cause": {
            cause: {"compliant": sum(1 for r in refusals if r["cause"] == cause
                                     and not r["violating_in_corpus"]),
                    "repaired": sum(1 for r in refusals if r["cause"] == cause
                                    and r["violating_in_corpus"])}
            for cause in sorted({r["cause"] for r in refusals})},
        "recovered": {"compliant": sum(1 for r in refusals if r["recovered"]
                                       and not r["violating_in_corpus"]),
                      "repaired": sum(1 for r in violating if r["recovered"])},
        "halting": {"compliant": sum(1 for r in refusals if r["essential"] and not r["recovered"]
                                     and not r["violating_in_corpus"]),
                    "repaired": sum(1 for r in violating
                                    if r["essential"] and not r["recovered"])},
        "repaired_rows": violating,
    }


def crc_curve(corpus, settings) -> dict:
    from adra.context.conformal import calibrate, crc_threshold, minimum_n, task_loss
    from adra.context.evaluate import CONFORMAL_ALPHAS, CONFORMAL_ARMS, temporal_split

    calibration = calibrate(corpus, CONFORMAL_ARMS["conformal_a0.10"], settings)
    # The guarantee of conformal risk control also needs the most permissive threshold (the
    # whole scope-gated pool) to keep each task's loss within the level; an applicable unit
    # the scope layer removed is missed at every threshold. Measured on both sides of the split.
    split = temporal_split(corpus.tasks, corpus.rules, corpus.manifest.split_cutoff)
    held_out = calibrate(corpus, CONFORMAL_ARMS["conformal_a0.10"], settings, tasks=split.test,
                         source="held-out tasks")
    full_pool_loss = {
        "calibration_max": round(max(task_loss(t, None) for t in calibration.tasks), 9),
        "held_out_max": round(max(task_loss(t, None) for t in held_out.tasks), 9),
        "calibration_tasks": len(calibration.tasks), "held_out_tasks": len(held_out.tasks)}
    tasks = [t for t in calibration.tasks]
    n = len(tasks)
    # The loss sum at +inf (M alone), then one step down per distinct score.
    base = sum((t.n_applicable - t.mandatory_hits) / t.n_applicable
               for t in tasks if t.n_applicable)
    steps: dict[float, float] = {}
    unranked = 0.0
    for t in tasks:
        if not t.n_applicable:
            continue
        for s in t.scores:
            if s is None:
                unranked += 1.0 / t.n_applicable
            else:
                steps[s] = steps.get(s, 0.0) + 1.0 / t.n_applicable
    points = [{"threshold": None, "label": "mandatory only", "empirical": base / n,
               "corrected": (base + 1.0) / (n + 1)}]
    total = base
    for s in sorted(steps, reverse=True):
        total -= steps[s]
        points.append({"threshold": round(s, 12), "empirical": round(total / n, 9),
                       "corrected": round((total + 1.0) / (n + 1), 9)})
    full = total - unranked
    chosen = {}
    for alpha in CONFORMAL_ALPHAS:
        th = crc_threshold(calibration, alpha)
        chosen[f"{alpha:.2f}"] = {"kind": th.kind, "lambda_hat": th.record_value,
                                  "corrected_risk": th.corrected_risk,
                                  "empirical_risk": th.empirical_risk, "n": th.n,
                                  "minimum_n": minimum_n(alpha)}
    return {"base": calibration.base, "score": calibration.score, "n": n,
            "source": calibration.source,
            "full_pool": {"empirical": round(full / n, 9),
                          "corrected": round((full + 1.0) / (n + 1), 9)},
            "full_pool_loss": full_pool_loss,
            "points": points, "chosen": chosen}


def run_events(runs_dir: Path) -> dict:
    from adra import PullRequestSource, Settings, run_skill

    events = []
    blocking = []

    def sink(event) -> None:
        payload = event.payload
        label = getattr(payload, "node", None)
        if event.type == "tool.result":
            label = payload.name
        if event.type == "critic.verdict":
            for f in payload.blocking:
                blocking.append({"severity": str(f.severity), "category": f.category,
                                 "rubric_id": f.rubric_id, "source": f.source})
        events.append({"seq": event.seq, "type": event.type, "label": label})

    settings = Settings(runs_dir=runs_dir)
    result = run_skill("code_review", settings=settings,
                       source=PullRequestSource(number=101, binding={"provider": "emulator"}),
                       on_event=sink, timeout=300)
    return {"skill": "code_review", "source": "emulator pull request 101",
            "provider": settings.provider, "status": result.status, "reason": result.reason,
            "events": sorted(events, key=lambda e: e["seq"]),
            "blocking": sorted(blocking, key=lambda f: (f["severity"], f["category"] or "",
                                                        f["rubric_id"] or ""))}


def rubric_items() -> list[dict]:
    from adra.rubric import RUBRIC

    return [{"id": i.id, "title": i.title, "severity": str(i.severity.value
                                                         if hasattr(i.severity, "value")
                                                         else i.severity),
             "category": i.category, "kind": i.kind, "applies_to": list(i.applies_to)}
            for i in RUBRIC]


def defaults() -> dict:
    from adra.config import ROLES, Settings
    from adra.context import evaluate as ev
    from adra.context.conformal import LOSS_BOUND
    from adra.context.models import STATEMENT_LINE, ConformalParams, MethodSpec
    import inspect

    from adra.context.plan_gate import arms as gate_arms
    from adra.context.plan_gate.gate import gate
    from adra.context.plan_gate.models import MUTATING, Plan
    from adra.judge import DEFAULT_RUBRIC

    s = Settings()
    return {
        "settings": {"provider": s.provider, "max_rounds": s.max_rounds,
                     "critic_runs": s.critic_runs, "refute": s.refute, "roles": list(ROLES)},
        "judge_weights": dict(DEFAULT_RUBRIC),
        "method_spec": MethodSpec().model_dump(mode="json"),
        "conformal_params": ConformalParams().model_dump(mode="json"),
        "loss_bound": LOSS_BOUND,
        "statement_line": STATEMENT_LINE,
        "eval_depth": ev.EVAL_DEPTH,
        "budgets": list(ev.BUDGETS),
        "seed": ev.DEFAULT_SEED,
        "resamples": ev.DEFAULT_RESAMPLES,
        "conformal_alphas": list(ev.CONFORMAL_ALPHAS),
        "criteria": [dict(c) for c in ev.CRITERIA],
        "gate_thresholds": {"reduction": ev.GATE_CRITERION_REDUCTION,
                            "cup_drop": ev.GATE_CRITERION_CUP_DROP,
                            "false_blocks": ev.GATE_CRITERION_FALSE_BLOCKS,
                            "conformal_gain": ev.CONFORMAL_CRITERION_GAIN},
        "gate_max_rounds": gate_arms.MAX_ROUNDS,
        "gate_arm_descriptions": dict(gate_arms.ARM_DESCRIPTIONS),
        "mutating_action_classes": sorted(MUTATING),
        "gate_on_unchecked": inspect.signature(gate).parameters["on_unchecked"].default,
        "plan_reads_free": Plan.model_fields["reads_free"].default,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs-dir", required=True, type=Path,
                        help="scratch folder for the record of the offline review run")
    args = parser.parse_args(argv)

    from adra.context.corpus import load_corpus
    from adra.context.settings import load_context_settings

    env = environment()
    write_json(DATA / "environment.json", env)
    print("versions:", env)
    write_json(DATA / "defaults.json", defaults())
    write_json(DATA / "rubric.json", rubric_items())
    corpus = load_corpus()
    write_json(DATA / "corpus_stats.json", corpus_stats(corpus))
    stats = scenario_stats()
    write_json(DATA / "scenario_stats.json", stats)
    print("scenarios:", stats)
    misses = gate_misses()
    write_json(DATA / "gate_misses.json", misses)
    print("plan gate misses:", misses["missed"], misses["by_type_and_noise"])
    blocks = gate_false_blocks()
    write_json(DATA / "gate_false_blocks.json", blocks)
    print("plan gate false blocks:", blocks["refusals_counted"], "counted,",
          blocks["compliant_refused"], "compliant,", blocks["repaired_violating_refused"],
          "repaired violating; rate as counted", blocks["rate_as_counted"],
          "over compliant calls", blocks["rate_over_compliant_calls"])
    events = run_events(args.runs_dir)
    write_json(DATA / "run_events.json", events)
    print("review run:", events["status"], "with", len(events["events"]), "events")
    settings = load_context_settings()
    curve = crc_curve(corpus, settings)
    write_json(DATA / "crc_curve.json", curve)
    print("calibration:", curve["n"], "tasks, score", curve["score"], "chosen", curve["chosen"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
