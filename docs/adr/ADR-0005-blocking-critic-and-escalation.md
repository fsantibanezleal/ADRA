# ADR-0005 · Blocking critic + human escalation (never silent approval)

**Status:** Accepted

## Context
The value of adversarial review is lost if the critic is advisory. High-consequence calls
(merging, pushing, risk claims) must stay human-owned.

## Decision
The critic is **mandatory and blocking**, run in two passes (deterministic hard-floor + LLM
semantic attacks) over the same rubric. An artifact is `accepted` only when no blocking
finding survives; otherwise the loop revises up to `max_rounds` and then `escalate`s to a
human with the evidence and a recommendation (amended 2026-12-17, issue 36: when every blocker
comes from deterministic grounding, the run escalates after one critic pass, since no revision
of the draft can clear it). The judge uses a separate model with
swap-and-average + reference anchoring; disagreement under position swap routes to escalation.

## Consequences
- Automation is never silent approval; escalation is correct behavior, not failure.
- The LLM-as-judge's known biases (position, verbosity, self-preference) are mitigated and
  its raw verdicts are logged.

## Amendment 2026-12-17 (issue 38): the judge is a comparison API, not a loop stage
The run loop never called the judge: accept or escalate has always been the blocking
critic's decision, and the documents that drew the judge as a governing stage overstated it.
The judge is now a public comparison API outside the loop: `adra.judge.compare_runs(store,
run_a, run_b, *, model, settings, reference)` scores the artifacts of two stored runs with
swap-and-average and reference anchoring and returns a `RunComparison` (winner, or none when
the averaged scores tie, `position_consistent`, the scores and the judge model);
`RunStore.compare` and `python -m adra runs compare A B` are its other entry points, and
`rank_drafts(model, drafts, reference)` orders candidate drafts. A comparison that is not
stable under the position swap is reported as such for a human to read; it changes no run's
decision. The node names hold no `judge` stage, and a test fails if the loop ever calls the
judge.

The critic now also applies the finding filter (rules packs and the intake's intended
change) before the decision; a deterministic BLOCKER is dropped only by a pack rule that
names its rubric id, and an intent declaration never silences one. Filtered findings stay
in `critic.verdict` and in the report.
