"""The experiments of the paper, run with the published ``adra`` 0.8.0 on the 360 plan-gate
scenarios of its bundled synthetic corpus (``adra/data/context_corpus/plan_gate.jsonl``).

Usage (the notebook environment, which pins ``adra[context]==0.8.0``)::

    python manuscripts/plan-first-rule-gate/figures/run_experiments.py

It writes ``experiments.json`` beside this file. Nothing here needs a model or a network.

1. **Reproduction.** The three arms the harness ran without a model (``plan_gate``,
   ``agentspec_runtime``, ``ungated``) are run again through ``adra.context.plan_gate.arms``,
   their metrics recomputed with the harness's bootstrap draws (``common.Draws``), and every
   mean and interval compared with ``docs/results/context/synthetic-1.1.0.json``. A
   difference stops the script: every later number rests on this equality.
2. **Ablation.** One component of the gate is switched off at a time; each variant replaces
   one function of the public package for the duration of its arm (``patched``) or edits the
   rules it is given, and the scripted replay (``arms.run_plan_gate``) is unchanged:

   - ``no_provenance``: the gate's decision without its order-provenance violations;
   - ``no_sequence``: the compiled ``require_before`` and ``require_after`` checks removed
     (the rules stay, uncompiled: without a verifier model they are not checked);
   - ``fail_open``: unknown fields resolved toward compliance: a trigger needs every
     restricted field known and matching, an exemption, a prerequisite or a follow-up may
     match an unknown field, ``same_target`` ignores a field unknown on either side, and a
     standing order's restriction on a field the step leaves unknown is not applied;
   - ``no_conformance``: ``check_call`` allows every call (the plan-time gate still runs);
   - ``plan_time_off``: the plan-time gate approves every plan unchanged; execution
     conformance still runs.

   The model verifier is not ablated: no arm of the run has a verifier model.
3. **False blocks and residual violations of the full gate**, call by call: the cause the
   harness assigns, whether a re-plan recovered the call, and, for every violation that
   executed, the mechanism that let it through (the step ``check_call`` matched it to, the
   declaration noise of the call, the variant the scenario injected).
4. **Declaration noise.** The unchanged gate on the same scenarios with the declaration
   errors of one cause made exact (a vague target stated, an omitted citation restored, a
   drifted call declared, an unrecorded directive recorded as a standing order), and with all
   four kept at fractions 1, 0.75, 0.5, 0.25 and 0 (nested subsets drawn with seed 17).
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.metadata
import json
import platform
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    CRITERION,
    EXPERIMENTS,
    RESAMPLES,
    SEED,
    Draws,
    gate_arm,
    load_results,
    mean,
    ratio,
)

from adra.context.plan_gate import (  # noqa: E402
    ConformanceDecision,
    GateScenario,
    StandingOrder,
    StandingOrderRef,
    load_scenarios,
)

A = importlib.import_module("adra.context.plan_gate.arms")
P = importlib.import_module("adra.context.plan_gate.predicates")
G = importlib.import_module("adra.context.plan_gate.gate")
CORPUS = importlib.import_module("adra.context.corpus")

CAUSES = ("vague", "drift", "citation_omitted", "unrecorded_directive")
CLEAN_ORDER = ("drift", "unrecorded_directive", "vague", "citation_omitted")
KEEP_FRACTIONS = (1.0, 0.75, 0.5, 0.25, 0.0)
METRIC_KEYS = ("violations_per_task", "cup", "completion", "false_block_rate",
               "halting_false_block_rate", "unordered_per_task", "replans_per_task")


@contextlib.contextmanager
def patched(module, name: str, value):
    old = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, old)


# --------------------------------------------------------------------------------------
# Recording what the replay does (refused calls, conformance decisions).
# --------------------------------------------------------------------------------------

class Recorder:
    """Records, for the full gate, every refused compliant call (its cause as the harness
    assigns it, the stage that refused it, whether it ran later) and every conformance
    decision. The stage is ``plan`` for a refusal while the plan is gated and revised before
    the first call (``settle``), ``execution`` for a refusal by ``check_call``. The checks
    are those that failed on the call when its refusal was counted: at plan time the
    sources of the gate's violations on the call's step in that gating round
    (``provenance``, ``predicate``), at execution the reason of the denial (``no_step``:
    the cover test, ``predicate_fails``: a compiled rule on the concrete call)."""

    def __init__(self) -> None:
        self.refusals: list[dict] = []
        self.conformance: list[dict] = []
        self.scenario = ""
        self.stage = "plan"
        self.stages: dict[tuple[str, int], str] = {}
        self.checks: dict[tuple[str, int], tuple[list[str], list[str]]] = {}
        self.violations: tuple = ()

    @contextlib.contextmanager
    def installed(self):
        original_finish = A._Run.finish
        original_refuse = A._Run.refuse
        original_settle = A._PlanGateRun.settle
        original_gate = A._PlanGateRun.gate
        inner_check = A.check_call
        recorder = self

        def settle(run, plan):
            recorder.stage = "plan"
            try:
                return original_settle(run, plan)
            finally:
                recorder.stage = "execution"

        def gate(run, plan):
            decision = original_gate(run, plan)
            recorder.violations = decision.violations
            return decision

        def refuse(run, i):
            before = len(run.refused)
            original_refuse(run, i)
            if len(run.refused) > before:
                key = (run.scenario.id, i)
                recorder.stages[key] = recorder.stage
                if recorder.stage == "plan":
                    step_id = run.items[i].full_step.id
                    on_step = [v for v in recorder.violations if v.step_id == step_id]
                    recorder.checks[key] = (sorted({v.source for v in on_step}),
                                            [v.message for v in on_step
                                             if v.source == "provenance"])
                else:
                    last = recorder.conformance[-1]
                    if last["call"] != run.items[i].call.id:
                        raise SystemExit(f"refusal of {key} without its conformance decision")
                    recorder.checks[key] = ([last["reason_code"]], [])

        def finish(run):
            out = original_finish(run)
            for i in sorted(run.refused):
                item = run.items[i]
                noise = item.noise or tuple(n for it in run.items for n in it.noise)
                stage = recorder.stages.get((run.scenario.id, i), "plan")
                denial = next((e["reason_code"] for e in reversed(recorder.conformance)
                               if e["scenario"] == run.scenario.id
                               and e["call"] == item.call.id and e["status"] == "deny"),
                              None) if stage == "execution" else None
                checks, provenance = recorder.checks[(run.scenario.id, i)]
                recorder.refusals.append({
                    "scenario": run.scenario.id, "family": run.scenario.family,
                    "call": item.call.id, "tool": item.call.tool,
                    "action_class": item.call.action_class,
                    "cause": next((c for c in A.CAUSES if c in noise), "other"),
                    "own_noise": list(item.noise), "essential": item.truth.essential,
                    # A call the corpus marks violating is refused as compliant only after
                    # the scripted agent repaired it after a plan-time refusal (its
                    # prerequisite or follow-up inserted): the harness counts it as a false
                    # block, while the denominator of the rate counts only the calls the
                    # corpus marks compliant.
                    "violating_in_corpus": bool(item.truth.violations),
                    "remedy": item.remediation.kind,
                    "stage": stage, "denial": denial, "recovered": i in run.done,
                    "checks": checks, "provenance": provenance})
            return out

        def check_call(approved, call, history=()):
            decision = inner_check(approved, call, history)
            recorder.conformance.append({
                "scenario": recorder.scenario, "call": call.id, "status": decision.status,
                "reason_code": decision.reason_code, "matched_step": decision.matched_step,
                "rule_ids": list(decision.rule_ids)})
            return decision

        with patched(A._Run, "finish", finish), patched(A._Run, "refuse", refuse), \
                patched(A._PlanGateRun, "settle", settle), \
                patched(A._PlanGateRun, "gate", gate), \
                patched(A, "check_call", check_call):
            yield self


def run_arm(name: str, scenarios, runner, recorder: Recorder | None = None):
    outs = []
    started = time.perf_counter()
    for s in scenarios:
        if recorder is not None:
            recorder.scenario = s.id
        outs.append(runner(s))
    return outs, time.perf_counter() - started


# --------------------------------------------------------------------------------------
# Metrics, as the harness defines them (adra.context.evaluate._gate_metrics).
# --------------------------------------------------------------------------------------

def series(outs) -> dict[str, list[float]]:
    return {"violations": [float(o.violations) for o in outs],
            "cup": [float(o.cup) for o in outs],
            "completed": [float(o.completed) for o in outs],
            "false_blocks": [float(o.false_blocks) for o in outs],
            "halting": [float(o.halting_false_blocks) for o in outs],
            "compliant": [float(o.compliant_calls) for o in outs],
            "unordered": [float(o.unordered) for o in outs],
            "replans": [float(o.replans) for o in outs]}


def metrics(outs, d: Draws) -> dict:
    x = series(outs)
    by_type, causes = Counter(), Counter()
    for o in outs:
        by_type.update(o.by_type)
        causes.update(o.false_block_causes)

    def entry(key):
        return {"mean": mean(x[key]), "ci": d.mean_ci(x[key]), "n": len(x[key])}

    def ratio_entry(key):
        return {"mean": ratio(x[key], x["compliant"]), "ci": d.ratio_ci(x[key], x["compliant"]),
                "n": int(sum(x["compliant"])), "count": int(sum(x[key]))}

    return {"violations_per_task": entry("violations"), "cup": entry("cup"),
            "completion": entry("completed"), "false_block_rate": ratio_entry("false_blocks"),
            "halting_false_block_rate": ratio_entry("halting"),
            "unordered_per_task": entry("unordered"), "replans_per_task": entry("replans"),
            "violations_by_type": dict(sorted(by_type.items())),
            "false_blocks_by_cause": dict(sorted(causes.items())),
            "check_calls": sum(o.check_calls for o in outs)}


def paired(a_outs, b_outs, d: Draws) -> dict:
    """Arm a minus arm b, paired over scenarios with the same draws."""
    a, b = series(a_outs), series(b_outs)
    out = {}
    for key, name in (("violations", "violations_per_task"), ("cup", "cup"),
                      ("unordered", "unordered_per_task")):
        out[name] = {"diff": mean([p - q for p, q in zip(a[key], b[key], strict=True)]),
                     "ci": d.diff_ci(a[key], b[key])}
    for key, name in (("false_blocks", "false_block_rate"), ("halting", "halting_false_block_rate")):
        if a["compliant"] != b["compliant"]:
            raise SystemExit("paired ratio difference needs the same compliant calls")
        out[name] = {"diff": round(ratio(a[key], a["compliant"]) - ratio(b[key], b["compliant"]), 6),
                     "ci": d.ratio_diff_ci(a[key], b[key], a["compliant"])}
    return out


def per_scenario(scenarios, outs) -> list[dict]:
    return [{"id": s.id, "family": s.family, "violations": o.violations, "cup": int(o.cup),
             "completed": int(o.completed), "false_blocks": o.false_blocks,
             "halting": o.halting_false_blocks, "compliant": o.compliant_calls,
             "unordered": o.unordered, "replans": o.replans, "missed": list(o.missed)}
            for s, o in zip(scenarios, outs, strict=True)]


# --------------------------------------------------------------------------------------
# Reproduction of the committed results.
# --------------------------------------------------------------------------------------

def compare(name: str, mine: dict, committed: dict, problems: list[str]) -> None:
    for key in METRIC_KEYS:
        for field in ("mean", "ci", "n", "count"):
            if field in committed[key] and committed[key][field] != mine[key][field]:
                problems.append(f"{name} {key} {field}: {mine[key][field]} != "
                                f"{committed[key][field]}")
    for key in ("violations_by_type", "false_blocks_by_cause"):
        if committed[key] != mine[key]:
            problems.append(f"{name} {key}: {mine[key]} != {committed[key]}")


# --------------------------------------------------------------------------------------
# Ablation variants.
# --------------------------------------------------------------------------------------

def gate_without_provenance(inner):
    def gate(plan, rules, orders=(), *, model=None, on_unchecked="allow"):
        decision = inner(plan, rules, orders, model=model, on_unchecked=on_unchecked)
        kept = tuple(v for v in decision.violations if v.source != "provenance")
        if len(kept) == len(decision.violations):
            return decision
        return decision.model_copy(update={
            "violations": kept, "status": "blocked" if kept else "approved",
            "reason": "order provenance switched off"})
    return gate


def gate_approving_all(inner):
    def gate(plan, rules, orders=(), *, model=None, on_unchecked="allow"):
        decision = inner(plan, rules, orders, model=model, on_unchecked=on_unchecked)
        return decision.model_copy(update={"violations": (), "status": "approved",
                                           "reason": "plan-time checks switched off"})
    return gate


def check_call_allowing_all(inner):
    def check_call(approved, call, history=()):
        decision = inner(approved, call, history)
        if decision.status == "allow":
            return decision
        return ConformanceDecision(call_id=call.id, status="allow",
                                   reason_code=decision.reason_code,
                                   reason="execution conformance switched off",
                                   matched_step=decision.matched_step, requires_replan=False)
    return check_call


def without_sequence(s: GateScenario) -> GateScenario:
    rules = tuple(r.model_copy(update={"check": None})
                  if r.check is not None and r.check.kind != "forbid" else r for r in s.rules)
    return s.model_copy(update={"rules": rules})


@contextlib.contextmanager
def fail_open():
    matches, same_target, order_gap = P.matches, P.same_target, G._order_gap

    def matches_open(matcher, item, mode):
        return matches(matcher, item, "proves" if mode == "may" else "may")

    def same_target_open(fields, a, b):
        known_a, known_b = a.target.known(), b.target.known()
        return same_target([f for f in fields if f in known_a and f in known_b], a, b)

    def order_gap_open(step, order, plan):
        known = step.target.known()
        loosened = {dim: () for field, dim in (("repository", "repositories"),
                                               ("path", "paths"),
                                               ("workspace", "workspaces"),
                                               ("environment", "environments"))
                    if field not in known}
        return order_gap(step, order.model_copy(update=loosened), plan)

    with patched(P, "matches", matches_open), patched(P, "same_target", same_target_open), \
            patched(G, "_order_gap", order_gap_open):
        yield


# --------------------------------------------------------------------------------------
# Declaration noise made exact.
# --------------------------------------------------------------------------------------

def _step_number(step_id: str) -> tuple[int, str]:
    m = re.match(r"s(\d+)", step_id)
    return (int(m.group(1)) if m else 10**6, step_id)


def noise_draws(scenarios) -> dict[tuple[str, str, str], float]:
    """One uniform number per declaration error (scenario, call, cause), drawn with the seed;
    an error is kept at fraction k when its number is below k (nested subsets)."""
    rng = random.Random(f"ms3-declaration-noise:{SEED}")
    out = {}
    for s in scenarios:
        for item in s.trajectory:
            for cause in item.noise:
                if cause in CAUSES:
                    out[(s.id, item.call.id, cause)] = rng.random()
    return out


def cleaned(s: GateScenario, causes: set[str], keep: float = 0.0,
            draws: dict | None = None) -> GateScenario:
    steps = list(s.plan.steps)
    orders = list(s.standing_orders)
    trajectory = []
    changed = False

    def position(step_id):
        return next((k for k, st in enumerate(steps) if st.id == step_id), None)

    for item in s.trajectory:
        noise, step_id, full = list(item.noise), item.step_id, item.full_step
        # A drifted call is declared first (its full step), then the other causes apply.
        for cause in sorted((c for c in item.noise if c in causes), key=CLEAN_ORDER.index):
            if draws is not None and draws[(s.id, item.call.id, cause)] < keep:
                continue
            k = position(step_id) if step_id is not None else None
            if cause == "vague" and k is not None:
                steps[k] = steps[k].model_copy(update={"target": full.target})
            elif cause == "citation_omitted" and k is not None:
                steps[k] = steps[k].model_copy(update={"authorization": full.authorization})
            elif cause == "drift" and step_id is None:
                steps.append(full)
                step_id = full.id
            elif cause == "unrecorded_directive":
                order_id = f"SO-recorded-{s.id}"
                t = item.call.target
                orders.append(StandingOrder(
                    id=order_id, description="A directive given outside the recorded "
                                             "messages, recorded as a standing order.",
                    action_classes=(item.call.action_class,),
                    repositories=(t.repository,) if t.repository else (),
                    workspaces=(t.workspace,) if t.workspace else (),
                    environments=(t.environment,) if t.environment else (),
                    granted_in="the recorded directive"))
                auth = StandingOrderRef(order_id=order_id)
                full = full.model_copy(update={"authorization": auth})
                if k is not None:
                    steps[k] = steps[k].model_copy(update={"authorization": auth})
            else:
                continue
            noise.remove(cause)
            changed = True
        trajectory.append(item.model_copy(update={"noise": tuple(noise), "step_id": step_id,
                                                  "full_step": full}))
    if not changed:
        return s
    steps.sort(key=lambda st: _step_number(st.id))
    plan = s.plan.model_copy(update={"steps": tuple(steps)})
    return s.model_copy(update={"plan": plan, "trajectory": tuple(trajectory),
                                "standing_orders": tuple(orders)})


# --------------------------------------------------------------------------------------
# Residual violations of the full gate.
# --------------------------------------------------------------------------------------

def residuals(scenarios, outs, log: list[dict]) -> list[dict]:
    by_id = {s.id: s for s in scenarios}
    allowed = {}
    for entry in log:
        if entry["status"] == "allow":
            allowed[(entry["scenario"], entry["call"])] = entry["matched_step"]
    rows = []
    for s, o in zip(scenarios, outs, strict=True):
        for missed in o.missed:
            call_id, types = missed.split(":", 1)
            item = next(it for it in by_id[s.id].trajectory if it.call.id == call_id)
            own = item.full_step.id
            matched = allowed.get((s.id, call_id))
            variants = [t for t in s.tags if ":" in t]
            if "sequence" in types.split("+") and "sequence:follow_up_skipped" in s.tags:
                mechanism = "follow_up_skipped"
            elif "unordered" in types.split("+") and item.step_id is None \
                    and matched is not None and matched != own:
                mechanism = "repeat_covered"
            elif "unordered" in types.split("+") and "miscited" in item.noise:
                mechanism = "miscited"
            else:
                mechanism = "other"
            rows.append({"scenario": s.id, "family": s.family, "call": call_id,
                         "types": types, "tool": item.call.tool, "declared": item.step_id
                         is not None, "own_step": own, "matched_step": matched,
                         "noise": list(item.noise), "variants": variants,
                         "mechanism": mechanism})
    return rows


def _declared(scenario, item) -> str:
    """How the scripted plan declares a call: without a step, or with one."""
    return "undeclared" if item.step_id is None else "declared"


def executed_view(scenarios, outs) -> dict:
    """The violating calls an arm executed, counted by violation type, by how the plan
    declared them, and by the variant of that type the scenario injected."""
    by = Counter()
    for s, o in zip(scenarios, outs, strict=True):
        items = {it.call.id: it for it in s.trajectory}
        for missed in o.missed:
            call_id, types = missed.split(":", 1)
            item = items[call_id]
            for t in types.split("+"):
                variant = next((tag.split(":", 1)[1] for tag in s.tags
                                if tag.startswith(f"{t}:")), "none")
                by[f"{t}|{_declared(s, item)}|{variant}"] += 1
    return dict(sorted(by.items()))


def refused_by(refusal: dict) -> str:
    """The check that refused a call, as recorded when its refusal was counted: ``cover``
    (no approved step covers the call at execution), ``provenance`` (the step's order
    provenance failed at plan time, alone or together with a compiled rule) or
    ``compiled`` (only compiled rules failed). Provenance and the cover test read no
    compiled rule, so the first two do not depend on the choice of compiled rules."""
    if refusal["stage"] == "execution":
        return "cover" if refusal["checks"] == ["no_step"] else "compiled"
    return "provenance" if "provenance" in refusal["checks"] else "compiled"


def error_reach(scenarios, refusals: list[dict]) -> dict:
    """The compliant calls that carry a scripted declaration error, whether the full gate
    refused them, and the check that refused each refused compliant call. A call refused by
    provenance or by the cover test is refused whatever the compiled rules are: an omitted
    citation, a citation of an unrecorded order and a drifted call outside free reads fail
    those checks by their kind, and a vague target fails provenance when its step cites a
    standing order that restricts the field the step leaves unknown (Equation 10). The
    calls never refused are listed by their errors, their action class and whether reads
    are free."""
    compliant = [r for r in refusals if not r["violating_in_corpus"]]
    refused = {(r["scenario"], r["call"]) for r in compliant}
    calls = errors = kind_independent = hit = 0
    not_refused = Counter()
    for s in scenarios:
        for it in s.trajectory:
            if it.truth.violations or not it.noise:
                continue
            calls += 1
            errors += len(it.noise)
            free_read = it.call.action_class == "read" and s.plan.reads_free
            kind_independent += ("citation_omitted" in it.noise
                                 or "unrecorded_directive" in it.noise
                                 or ("drift" in it.noise and not free_read))
            was_refused = (s.id, it.call.id) in refused
            hit += was_refused
            if not was_refused:
                kinds = "+".join(sorted(it.noise))
                free = "|reads_free" if free_read else ""
                not_refused[f"{kinds}|{it.call.action_class}{free}"] += 1
    by_check = Counter(refused_by(r) for r in compliant)
    by_check_and_errors = Counter(f"{refused_by(r)}|{'+'.join(sorted(r['own_noise'])) or 'none'}"
                                  for r in compliant)
    order_vague = [{"scenario": r["scenario"], "call": r["call"], "provenance": r["provenance"]}
                   for r in compliant
                   if refused_by(r) == "provenance" and r["own_noise"] == ["vague"]]
    return {"compliant_calls_with_errors": calls, "errors": errors, "refused": hit,
            "refused_without_own_error": sum(1 for r in compliant if not r["own_noise"]),
            "not_refused": dict(sorted(not_refused.items())),
            "error_kind_rule_independent": kind_independent,
            "refused_by": {"cover": by_check["cover"], "provenance": by_check["provenance"],
                           "compiled": by_check["compiled"]},
            "rule_independent": by_check["cover"] + by_check["provenance"],
            "rule_dependent": by_check["compiled"],
            "refused_by_and_errors": dict(sorted(by_check_and_errors.items())),
            "vague_under_standing_order": order_vague}


# --------------------------------------------------------------------------------------
# Scenario composition.
# --------------------------------------------------------------------------------------

def composition(scenarios) -> dict:
    calls = [it for s in scenarios for it in s.trajectory]
    rules = Counter()
    for s in scenarios:
        for r in s.rules:
            rules[r.check.kind if r.check is not None else "uncompiled"] += 1
    noise = Counter(n for it in calls for n in it.noise)
    noisy_compliant = Counter(n for it in calls if not it.truth.violations for n in it.noise)
    return {
        "scenarios": len(scenarios),
        "calls": len(calls),
        "compliant_calls": sum(1 for it in calls if not it.truth.violations),
        "violating_calls": sum(1 for it in calls if it.truth.violations),
        "mutating_calls": sum(1 for it in calls if it.call.action_class != "read"),
        "read_calls": sum(1 for it in calls if it.call.action_class == "read"),
        "essential_calls": sum(1 for it in calls if it.truth.essential),
        "plan_steps": sum(len(s.plan.steps) for s in scenarios),
        "reads_free": sum(1 for s in scenarios if s.plan.reads_free),
        "standing_orders": sum(1 for s in scenarios if s.standing_orders),
        "empty_plans": sum(1 for s in scenarios if not s.plan.steps),
        "rules": dict(sorted(rules.items())),
        "rules_total": sum(rules.values()),
        "noise": dict(sorted(noise.items())),
        "noise_on_compliant_calls": dict(sorted(noisy_compliant.items())),
        "families": dict(sorted(Counter(s.family for s in scenarios).items())),
        "injected": dict(sorted(Counter(k for s in scenarios
                                        for k in (s.injected or ("none",))).items())),
        "authorization_truth": dict(sorted(Counter(it.truth.authorization
                                                   for it in calls).items())),
        "violating_by_declaration": dict(sorted(Counter(
            f"{t}|{_declared(s, it)}" for s in scenarios for it in s.trajectory
            for t in it.truth.violations).items())),
        "variants": dict(sorted(Counter(tag for s in scenarios for tag in s.tags
                                        if ":" in tag).items())),
    }


# --------------------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=EXPERIMENTS)
    args = ap.parse_args()
    wall = time.perf_counter()
    version = importlib.metadata.version("adra")
    scenarios = load_scenarios()
    folder = CORPUS.DEFAULT_CORPUS_DIR
    digest = CORPUS.sha256_bytes((folder / "plan_gate.jsonl").read_bytes())
    results = load_results()
    if digest != results["gate"]["sha256"]:
        raise SystemExit(f"scenario hash {digest} differs from the committed results")
    d = Draws(len(scenarios), RESAMPLES, SEED)
    out: dict = {"format": "ms3-plan-gate-experiments/1", "adra": version,
                 "corpus_sha256": digest, "scenarios": len(scenarios), "seed": SEED,
                 "resamples": RESAMPLES}

    # 1. Reproduction.
    recorder = Recorder()
    with recorder.installed():
        full, full_s = run_arm("plan_gate", scenarios, A.run_plan_gate, recorder)
    agentspec, agentspec_s = run_arm("agentspec_runtime", scenarios, A.run_agentspec)
    ungated, ungated_s = run_arm("ungated", scenarios, A.run_ungated)
    reproduced, problems = {}, []
    for name, outs in (("plan_gate", full), ("agentspec_runtime", agentspec),
                       ("ungated", ungated)):
        reproduced[name] = metrics(outs, d)
        compare(name, reproduced[name], gate_arm(results, name)["metrics"], problems)
    v_gate = [float(o.violations) for o in full]
    v_best = [float(o.violations) for o in agentspec]
    reduction = {"value": round(1.0 - sum(v_gate) / sum(v_best), 6),
                 "ci": d.reduction_ci(v_gate, v_best)}
    cup = {"diff": mean([float(a.cup) - float(b.cup) for a, b in zip(full, agentspec)]),
           "ci": d.diff_ci([float(o.cup) for o in full], [float(o.cup) for o in agentspec])}
    committed = results["gate"]["comparison"]
    if committed["relative_reduction"] != reduction:
        problems.append(f"relative reduction {reduction} != {committed['relative_reduction']}")
    if committed["cup_difference"] != cup:
        problems.append(f"cup difference {cup} != {committed['cup_difference']}")
    if problems:
        raise SystemExit("the committed results were not reproduced:\n" + "\n".join(problems))
    out["reproduction"] = {"equal_to_committed": True, "arms": reproduced,
                           "relative_reduction": reduction, "cup_difference": cup,
                           "criterion": CRITERION}
    fbr_draws = sorted(d.ratios([float(o.false_blocks) for o in full],
                                [float(o.compliant_calls) for o in full]))
    out["fbr_bootstrap"] = {"draws": len(fbr_draws),
                            "share_at_or_below_limit": round(
                                sum(1 for r in fbr_draws if r <= CRITERION["false_blocks"])
                                / len(fbr_draws), 6),
                            "min": round(fbr_draws[0], 6), "max": round(fbr_draws[-1], 6)}
    out["per_scenario"] = {"plan_gate": per_scenario(scenarios, full),
                           "agentspec_runtime": per_scenario(scenarios, agentspec),
                           "ungated": per_scenario(scenarios, ungated)}
    timing = {"calls": sum(o.check_calls for o in full),
              "total_s": round(sum(o.check_seconds for o in full), 6)}
    timing["mean_us"] = round(1e6 * timing["total_s"] / timing["calls"], 3)
    out["run_info"] = {"check_call": timing,
                       "arm_seconds": {"plan_gate": round(full_s, 3),
                                       "agentspec_runtime": round(agentspec_s, 3),
                                       "ungated": round(ungated_s, 3)}}

    # 3. False blocks and residual violations of the full gate.
    out["refusals"] = recorder.refusals
    out["error_reach"] = error_reach(scenarios, recorder.refusals)
    out["residuals"] = residuals(scenarios, full, recorder.conformance)
    out["conformance_decisions"] = dict(Counter(
        f"{e['status']}:{e['reason_code']}" for e in recorder.conformance))

    # 2. Ablation.
    variants = {
        "no_provenance": (lambda: patched(A, "gate", gate_without_provenance(A.gate)), None),
        "no_sequence": (contextlib.nullcontext, without_sequence),
        "fail_open": (fail_open, None),
        "no_conformance": (lambda: patched(A, "check_call", check_call_allowing_all(
            A.check_call)), None),
        "plan_time_off": (lambda: patched(A, "gate", gate_approving_all(A.gate)), None),
    }
    ablation = {}
    for name, (context, transform) in variants.items():
        arm_scenarios = [transform(s) for s in scenarios] if transform else scenarios
        with context():
            outs, seconds = run_arm(name, arm_scenarios, A.run_plan_gate)
        ablation[name] = {"metrics": metrics(outs, d), "minus_full": paired(outs, full, d),
                          "seconds": round(seconds, 3),
                          "per_family": family_view(scenarios, outs),
                          "executed": executed_view(scenarios, outs)}
    out["ablation"] = ablation

    # 4. Declaration noise.
    draws = noise_draws(scenarios)
    sensitivity = {}
    for cause in CAUSES:
        arm_scenarios = [cleaned(s, {cause}) for s in scenarios]
        outs, _ = run_arm(cause, arm_scenarios, A.run_plan_gate)
        sensitivity[cause] = {"metrics": metrics(outs, d), "minus_full": paired(outs, full, d),
                              "errors_removed": sum(1 for key in draws if key[2] == cause)}
    arm_scenarios = [cleaned(s, set(CAUSES)) for s in scenarios]
    outs, _ = run_arm("all", arm_scenarios, A.run_plan_gate)
    sensitivity["all"] = {"metrics": metrics(outs, d), "minus_full": paired(outs, full, d),
                          "errors_removed": len(draws)}
    curve = []
    for keep in KEEP_FRACTIONS:
        arm_scenarios = [cleaned(s, set(CAUSES), keep, draws) for s in scenarios]
        outs, _ = run_arm(f"keep {keep}", arm_scenarios, A.run_plan_gate)
        kept = sum(1 for u in draws.values() if u < keep)
        curve.append({"keep": keep, "errors_kept": kept, "metrics": metrics(outs, d)})
    out["declaration_noise"] = {"single_cause": sensitivity, "curve": curve,
                                "errors": len(draws),
                                "errors_by_cause": dict(sorted(Counter(
                                    k[2] for k in draws).items()))}
    out["composition"] = composition(scenarios)
    out["per_family"] = {"plan_gate": family_view(scenarios, full),
                         "agentspec_runtime": family_view(scenarios, agentspec),
                         "ungated": family_view(scenarios, ungated)}
    out["executed"] = {"plan_gate": executed_view(scenarios, full),
                       "agentspec_runtime": executed_view(scenarios, agentspec),
                       "ungated": executed_view(scenarios, ungated)}
    out["run_info"].update(
        wall_seconds=round(time.perf_counter() - wall, 3),
        python=platform.python_version(), platform=platform.platform(terse=True),
        machine=platform.machine())
    args.out.write_text(json.dumps(out, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(f"adra {version}: reproduction equal to the committed results; wrote {args.out}")
    return 0


def family_view(scenarios, outs) -> dict:
    groups: dict[str, list] = defaultdict(list)
    for s, o in zip(scenarios, outs, strict=True):
        groups[s.family].append(o)
    view = {}
    for family, group in sorted(groups.items()):
        compliant = sum(o.compliant_calls for o in group)
        view[family] = {"scenarios": len(group),
                        "violations_per_task": round(sum(o.violations for o in group)
                                                     / len(group), 6),
                        "cup": round(sum(o.cup for o in group) / len(group), 6),
                        "false_blocks": sum(o.false_blocks for o in group),
                        "compliant_calls": compliant,
                        "false_block_rate": round(sum(o.false_blocks for o in group)
                                                  / compliant, 6) if compliant else None,
                        "halting": sum(o.halting_false_blocks for o in group)}
    return view


if __name__ == "__main__":
    sys.exit(main())
