# ADR-0015 · Plan-gate predicates: three check kinds, unknown fields fail closed, path prefixes with a Windows case rule

**Status:** Accepted

## Context
The plan-first rule gate (`adra/context/plan_gate/`, issue 44; method page 10) checks a
typed plan before its first tool call, and execution conformance checks every call against
the approved plan. Both need rules in a form a program can evaluate, and both meet steps
and calls that do not say everything about where they act: a step may name a tool and a
repository but no path. How a predicate treats such an unknown field decides whether the
gate fails open (a rule silently stops applying) or closed. Paths add their own traps:
separators, `..`, and case on Windows.

Sources:

- Wang, Poskitt and Sun, "AgentSpec: Customizable Runtime Enforcement for Safe and
  Reliable LLM Agents", ICSE 2026, arXiv 2503.18666: rules as a trigger, a predicate check
  and an enforcement, evaluated on each action at run time.
- Python standard library: `fnmatch.fnmatchcase` (case-sensitive glob matching) and
  `posixpath.normpath`.

## Decision
- **Language.** A compiled rule is a `RuleCheck` in the trigger-predicate-enforcement form,
  over `StepMatcher`s (action classes, tools, repositories, paths, workspaces,
  environments; an empty dimension matches anything):
  - `forbid`: a step that matches `trigger` violates the rule unless it is proven to match
    `unless`;
  - `require_before`: a step that matches `trigger` needs an earlier step proven to match
    `requires` on the same target (the `same_target` fields known on both and equal);
  - `require_after`: the same with a later step.
  The enforcement is always to block the step, with the rule's `remediation` text. A rule
  whose form this language cannot express carries no check and goes to the plan verifier
  (ADR-0016).
- **Unknown fields fail closed.** A *trigger* treats an unknown field as matching any value
  (mode `may`), so a rule still applies to a step that does not say where it acts. An
  *exemption* (`unless`), a *prerequisite* and a *follow-up* must be *proven* (mode
  `proves`): every field they restrict must be known and match. `same_target` fields must
  be known on both steps. An unknown target is never read as matching nothing and never
  earns an exemption.
- **Values.** `tools` and `repositories` are glob patterns (`fnmatchcase`); `paths` are
  path prefixes; action classes, workspaces and environments are exact.
- **Paths.** Backslashes count as slashes; `.` and empty components are normalized away; a
  path with a `..` component never matches (it could leave the prefix); a prefix covers
  itself and everything under it (`src` covers `src/app.py`, not `srcx/app.py`). When either
  side looks like a Windows path (a drive letter or a backslash), the comparison ignores
  case, as Windows file systems do by default; otherwise case counts.
- **Order provenance.** A mutating step (`write`, `deploy`, `promote`, `comment`,
  `message`) needs an ordering span inside a message the plan carries, or a standing order
  that exists, has not expired at the plan's creation, lists the step's action class and
  covers its target: every dimension the order restricts must be known on the step and
  match (the `proves` mode). Otherwise the step is blocked as `unordered`. With no standing
  orders recorded, every mutating step needs a span.
- **Empty plan.** A plan without steps is approved only when the task's action classes are
  known and all `read`.
- **Call matching (execution conformance).** A call matches the first approved step with
  the same action class, the same tool and a target that covers the call's: a field the
  step leaves unknown covers any value (the gate already treated it as matching any
  target); a known field must be known on the call and equal, or cover it as a path
  prefix. A `read` call with no step is allowed only when the plan declares
  `reads_free` (default false); any other unmatched call is denied. The `forbid` and
  `require_before` checks run again on the concrete call with the executed calls as the
  earlier steps; `require_after` is left to the plan-time gate.

## Consequences
- The gate errs toward blocking: a vague step meets every rule that could apply to it and
  can never prove an exemption. On the synthetic scenarios, vague declarations are one of
  the causes of false blocks (recorded per cause in the results); the remediation tells the
  agent which field to state.
- A rule only restricts what its matcher names. A vague step passes a rule whose trigger
  does not depend on the field it left out; that is intended, and it is why rules should
  name the dimensions that matter.
- A step is not consumed by the call that executes it: a later call with the same tool,
  action class and target runs under the same step. Counting executions per step would need
  the plan to declare how many calls each step makes; this contract does not.
- Path matching is lexical. Symbolic links, junctions and mounted paths are not resolved;
  a caller that needs that resolves paths before building the call.
- Case-insensitive comparison applies only to paths that look like Windows paths; a POSIX
  path on a case-insensitive file system (some macOS volumes) still compares with case.
- `check_call` is pure computation over its arguments (no I/O, no model, no clock), so a
  pre-tool-use hook can call it on every call; its measured time per call is recorded in
  the run information of each evaluation.
