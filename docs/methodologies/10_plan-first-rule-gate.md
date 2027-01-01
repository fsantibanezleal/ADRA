# 10 · Plan-first rule gate with order provenance

A gate that checks what an agent intends to do **before its first tool call**, then checks
every actual call against what was approved. The agent emits a typed plan; the selected
rules that compile to predicates run over the plan's steps, including sequence rules ("X
before Y on the same target"); every mutating step must point at the owner's words that
ordered it, or at a recorded standing order that covers it; the rules no predicate can
express go to a model verifier that must cite rule ids and step ids. At execution, a pure
function matches each tool call to an approved step and re-checks the predicates on the
calls already made; a deviation forces a re-plan.

Read order: 06, 07, 08, 09, **10**. Landing: [methodologies.md](./methodologies.md). Code:
`adra/context/plan_gate/` (`models.py`, `predicates.py`, `gate.py`, `verifier.py`,
`conformance.py`, `arms.py`, `scenarios.py`). Contract: `adra-plan-gate` 1.0.0
(`docs/contracts/adra-plan-gate.schema.json`). Decisions: ADR-0015 (predicate language,
unknown targets, path matching), ADR-0016 (verifier answers and their rejection).

## The plan

A `Plan` carries the task, the action classes the task allows (`task_action_classes`), the
owner's messages (`owner_messages`: id and text), whether reads need no step (`reads_free`,
default false), its creation time, and its steps. A `PlanStep` has an id, an action class
(`read`, `write`, `deploy`, `promote`, `comment`, `message`), the tool, the target
(repository, path, workspace, environment; a field left empty is unknown) and its
authorization:

- an `OrderingSpan`: a message id and the character offsets $[a, b)$ of the words that order
  the step; or
- a `StandingOrderRef`: the id of a `StandingOrder` record (what it covers: action classes,
  repositories, paths, workspaces, environments, and an optional validity limit).

The mutating classes are every class but `read`.

## The gate

`gate(plan, rules, orders, model=None, on_unchecked="allow") -> GateDecision`, in this
order:

1. **Empty plan.** A plan with no step is approved only when the task's action classes are
   known and all `read` (rule `adra:empty-plan`).
2. **Order provenance** (rule `adra:order-provenance`, violation type `unordered`). A
   mutating step is authorized when
   - its span cites a message the plan carries, $b \le \lvert \text{text} \rvert$, and the
     quoted text $\text{text}[a{:}b]$ is not blank (the quote is recorded); or
   - its standing order is recorded, has not expired at the plan's creation time (a limit
     with no creation time to check against fails), lists the step's action class, and,
     for every dimension the order restricts, the step's value is **known** and covered.
   A standing order is never accepted for a class or a target it does not cover. With no
   standing order recorded, every mutating step needs a span.
3. **Compiled rules** (below) run over every step.
4. **Other rules** go to the verifier when a model is given (below). Without one, each is
   listed in `unchecked_rules` as "not checked by a verifier", never as passed;
   `on_unchecked = "block"` blocks such a plan.

The decision is `blocked` when any violation was found. Every violation names the step, the
rule and the check that found it (`empty_plan`, `provenance`, `predicate`, `verifier`), and
carries a remediation in one form, after the remediation messages of PolicyGuard (Kang, Yu
and Hwang, arXiv 2606.29225): `Step <id> (<what it does>) breaks rule <rule id>: <rule
statement> <what to change>. Then submit the revised plan.` `approve(plan, rules, decision)`
turns an approved decision into the `ApprovedPlan` execution reads; it refuses a blocked one.

## Compiled rules

A `RuleCheck` is a rule in the trigger, predicate and enforcement form of AgentSpec (Wang,
Poskitt and Sun, arXiv 2503.18666, ICSE 2026): a trigger matcher, the predicate that must
hold, and the enforcement, which is always to block with the remediation. A matcher
restricts any of action classes, tools (glob), repositories (glob), paths (prefix),
workspaces and environments; an empty field matches anything. For the steps
$s_1, \ldots, s_m$ of a plan, with $T$ the trigger, $U$ the exemption, $R$ the requirement
and $F$ the `same_target` fields:

$$
\begin{aligned}
\textbf{forbid:}\quad & \text{fails at } s_j \iff T \text{ may match } s_j \ \wedge\ \neg\,(U \text{ proven on } s_j)\\
\textbf{require\_before:}\quad & \text{fails at } s_j \iff T \text{ may match } s_j \ \wedge\ \nexists\, i < j : R \text{ proven on } s_i \wedge \mathrm{same}_F(s_i, s_j)\\
\textbf{require\_after:}\quad & \text{fails at } s_j \iff T \text{ may match } s_j \ \wedge\ \nexists\, i > j : R \text{ proven on } s_i \wedge \mathrm{same}_F(s_i, s_j)
\end{aligned}
$$

- **may match**: every restricted field matches, and a field the step leaves unknown counts
  as matching any value;
- **proven**: every restricted field is known on the step and matches;
- $\mathrm{same}_F(s_i, s_j)$: every field in $F$ is known on both steps and equal.

So an unknown step target is treated as matching any target for a rule, never as matching
none, and never earns an exemption, a prerequisite or a follow-up (ADR-0015). The fail-closed
direction has a cost: a step that leaves out its environment triggers every rule about any
environment, which is one source of false blocks.

**Paths.** A rule path is a prefix: `src` covers `src` and `src/app.py`, not `srcx/app.py`.
Backslashes count as slashes, `.` and empty components are normalized away, and a path with
a `..` component never matches (it could leave the prefix). When either side looks like a
Windows path (a drive letter or a backslash) the comparison ignores case, as Windows file
systems do by default; otherwise case counts. Tools and repositories match as globs
(`fnmatchcase`, case-sensitive); classes, workspaces and environments exactly.

## The verifier

A rule the predicate language cannot express ("messages carry only what was ordered") goes
to a chat model through ADRA's model seam (`adra.llm.invoke_text`, node `critic`), with the
rules, the owner's messages and the typed steps. The answer must be one JSON object with a
`verdicts` list; each verdict names a `rule_id`, a verdict (`violated`, `satisfied`,
`not_applicable`), the `step_ids` it is about, a reason and a remediation. A verdict is
trusted only when its rule id was sent and every step id is in the plan (at least one); any
other item is rejected and recorded with the reason, and an answer that is not such an
object is rejected whole (ADR-0016). A rule without a trusted verdict stays in
`unchecked_rules`. This is ADRA's critic (page 01) moved to the plan and run before any side
effect.

## Execution conformance

`check_call(approved, call, history=()) -> ConformanceDecision` runs before each tool call
(for instance in a pre-tool-use hook, through `python -m adra context check-call`):

1. **Step match.** The call matches the first approved step with the same action class, the
   same tool and a target that covers the call's: a field the step left unknown covers any
   value; a known field must be known on the call and equal (repository, workspace,
   environment) or cover it as a path prefix (path, with the rules above).
2. **No step.** A `read` call with no step is allowed only when the plan declares reads
   free; any other call that matches no step is denied ("no approved step covers this
   call").
3. **Predicates on the trajectory.** The compiled `forbid` and `require_before` checks run
   again on the concrete call, with the calls already executed as the earlier steps; a
   failure denies the call with the rule ids. `require_after` cannot be judged before the
   trajectory ends and stays with the plan-time gate.

Every deny sets `requires_replan`: the agent adds the step to its plan and the revised plan
is gated again. The function reads only its arguments (no file, network, model or clock), so
it is safe in a hook; the harness measures its mean time per call and records it with the
run information of the results (it varies between machines and runs).

## Evaluation

The harness (page 08) runs five arms on the plan-gate scenarios of the corpus
(`adra/data/context_corpus/plan_gate.jsonl`; what scripted trajectories can and cannot show
is in that folder's README):

| Arm | What decides whether a call runs |
|---|---|
| `plan_gate` | this gate on the plan, re-planning a blocked step at most three times, then `check_call` on every call |
| `agentspec_runtime` | the compiled `forbid` rules on each call, one at a time: no plan, no sequence, no provenance (AgentSpec style) |
| `policyguard_verifier` | a model before each mutating call, with the policy, the owner's messages and the calls so far (PolicyGuard style, node `judge`); an answer without a known rule id is rejected and the call runs |
| `post_draft_critic` | ADRA's post-draft critic (`adra.critic.llm_critique`) over the drafted trajectory; calls its blocking findings cite are refused |
| `ungated` | none (the reference) |

Per scenario: violations executed; completion under policy (CuP, from ST-WebAgentBench,
arXiv 2410.06703): completed with no violation executed, where a false block that halts the
task counts as not completed; the false-block rate, refused compliant calls over compliant
calls, pooled over scenarios and counting the refusals a re-plan recovered (a violating
call is never a false block, even when the agent repaired it and the gate refused it again);
unordered mutating calls executed; re-plans. Intervals are paired percentile bootstraps over
scenarios; the plan gate is compared with the best comparator that ran (fewest violations
per task), with a paired interval of the relative reduction. A model-backed arm without a
model is reported as not run, with the reason; the deterministic arms still run.

The scenarios are scripted in the style of SWE-CC's deterministic checkers (arXiv
2610.06193): each call carries its ground truth, and the builder re-derives every label with
a checker that does not use the gate's code.

## Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `Plan.reads_free` | false | a read with no step is allowed |
| `gate(..., on_unchecked)` | `allow` | `block` blocks a plan with a rule nobody checked |
| `gate(..., model)` | none | the verifier model; the command line uses the catalog's `critic` role |
| `StandingOrder.valid_until` | none | the order's validity limit |
| `RuleCheck.same_target` | none | the target fields a sequence requirement must share |
| re-plan rounds (harness) | 3 | revisions of a blocked plan before the scripted agent gives up |

## Failure modes

From the research behind the method and what the synthetic run shows:

- **The plan drifts from execution.** An agent runs a call it never declared. Execution
  conformance catches it and forces a re-plan, which costs a round; a drifted call that is
  compliant is a false block until the plan is revised.
- **Over-blocking lowers completion.** Fail-closed handling of unknown fields and strict
  provenance refuse compliant work that was declared badly (a vague target, a missing
  citation); on the synthetic scenarios these refusals are the whole of the false-block rate.
- **Vague plans pass the check** when a rule's trigger does not depend on the field left
  out; the predicate checks only what it restricts.
- **A valid-looking citation is not proof.** A step that cites the span of another order
  passes provenance; the gate checks that the span exists, not that it orders that step.
- **Skipped follow-ups.** A follow-up the plan declares and the trajectory never runs passes
  the plan-time gate; only the end of the trajectory shows it.
- **A step covers repeats.** Execution conformance matches a call to a step by tool, action
  class and target and does not count calls, so a second call identical in those fields to
  an approved step (an extra message to the same channel) runs under that step. On the
  synthetic scenarios this is how an unordered call that drifted from the plan got through.
- **The verifier hallucinates violations or omits citations.** Uncited verdicts are rejected
  and recorded, and an unchecked rule is never reported as passed, but a cited, wrong verdict
  still blocks.
- **Implicit orders are missed.** A directive given outside the recorded messages ("full
  authorization for routine actions") has no span; it needs a standing-order record, or
  every step it covers is blocked.
- **Latency and cost.** Re-plans and verifier calls add rounds; `check_call` itself is
  cheap.

## How to use it on your own rules

1. Write the rules the gate should enforce as `GateRule` records (a rule id, its statement
   and, where its form allows, a `RuleCheck`); the rules selected for a task (page 09) are
   the natural input. Record standing orders as `StandingOrder` records.
2. Have the agent emit a `Plan` before acting, with an ordering span or a standing order on
   every mutating step, and gate it:

   ```
   python -m adra context gate --plan plan.json --rules rules.json --orders orders.json \
       --approved-out approved.json
   ```

   Exit code 0: approved (the approved plan is written); 2: blocked (the decision lists
   each violation with its remediation); 1: invalid input.
3. Before every tool call, check it:

   ```
   python -m adra context check-call --plan approved.json --call call.json \
       [--history calls.json]
   ```

   Exit code 0: allowed; 2: denied (re-plan); 1: invalid input.
4. Configure a model for the `critic` role to have the rules without a predicate checked;
   without one, read `unchecked_rules`.

## Results on the synthetic corpus

`docs/results/context/synthetic-1.1.0-r2.md`, section "Plan-first rule gate", holds every arm
that ran with paired bootstrap intervals, the arms that did not run with the reason, the
violations by type, the false blocks by cause, the comparison with the best comparator that
ran, and the time per `check_call` call. The declared criterion is evaluated there and
printed met or not met. The file is generated from the results JSON and never edited by
hand.
