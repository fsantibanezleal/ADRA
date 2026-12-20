# ADR-0014 · Budget preflight: fits, split, compress, escalate, in that order; statement line = rule id and title

**Status:** Accepted

## Context
A conformal set (ADR-0013) is sized by the risk target, not by the token budget. When M
plus the set exceed the budget, the selection must not be truncated: a cut set loses the
recall the threshold was calibrated for, and nothing in the result would show it. U9a's
scope decision table already fails closed when the pinned rules alone exceed the budget
(page 06, `fail_closed`), but it has one outcome only. The conformal method needs to say
**what to do** when its set is too large: narrow the task, deliver a shorter form of each
rule, or hand the task to its owner. Each outcome must be deterministic and carry the
numbers that justify it, and the short form must come from a declared source, never from a
model summary that could change the rule.

## Decision
- **Order.** `adra.context.preflight.preflight` compares the tokens of M plus the conformal
  set with the budget (estimator of ADR-0012) and takes the first outcome of
  `PREFLIGHT_ORDER` that applies:
  1. `fits`: the whole set fits and is delivered in full text.
  2. `split_required`: the set does not fit, but splitting the task along a scope dimension
     gives parts that each fit. A dimension is offered when the query takes several action
     classes (one part per class; unknown action classes are split over the six classes),
     or when the query leaves a single-valued dimension (workspace, repository, task type,
     environment) unknown and the rules at stake name values for it (one part per named
     value, plus `*` for any other value; repository glob patterns are not values). A part
     keeps the rules whose scope does not fail on it, and its M is the pinned rules that
     hold on it. The record lists every dimension tried, its values and the tokens of each
     part; the dimensions whose parts all fit are named. M alone is delivered.
  3. `compressed`: no split fits, but statement lines do. First the candidates only are
     compressed and M stays in full text (`compressed_scope = "candidates"`); when that is
     still over the budget, every unit is (`"all"`).
  4. `escalate`: nothing fits; M alone is delivered in full text and the task goes to its
     owner with the numbers.
  Dimensions are tried in the contract's `SCOPE_DIMENSIONS` order, values in sorted order
  with `*` last, so the same query, rules and budget always give the same record.
- **Why this order.** A split keeps every rule in full text for a narrower task, so it
  loses nothing when the task can be narrowed; compression keeps every rule present but
  shortened, so it comes next; escalation is the last resort. Splitting first also means a
  task that names several action classes is asked to separate them before its rules are
  shortened.
- **Statement line.** The short form of a rule is `"{rule_id}: {title}"`
  (`adra.context.models.STATEMENT_LINE`), built from two existing fields of the rule unit
  and declared in the `adra-context` 1.1.0 contract. No model writes it; the full text is
  looked up by rule id when the reader needs it. Its tokens are counted with the same
  estimator as the full text.
- **Pinned rules.** M is delivered in every outcome, in full text except in the last stage
  of `compressed`, where it is delivered as statement lines. A pinned rule is never dropped.
- **Record.** `PreflightRecord` holds the outcome, the reason, the budget, the set's units
  and tokens, M's tokens, every split option with its part tokens, the fitting dimensions,
  and the tokens of both compression stages. `select` returns `fail_closed` (exit code 2 on
  the command line) for every outcome but `fits`.

## Consequences
- Nothing over the budget is ever truncated, and a reader sees from the record why the
  delivered context is smaller than the set.
- A statement line is only as informative as the rule's title. Corpora whose titles do not
  state the rule get less from compression; writing titles as one-line rules is the remedy,
  and the full text is one lookup away.
- `split_required` and `escalate` deliver M alone: the agent works with less context until
  the task is narrowed or the owner answers. That is the fail-closed direction by design.
- At a tight budget the conformal sets of a small $\alpha$ fail closed on most tasks (the
  synthetic run records the outcome counts per budget); the budget, not the method, is then
  the constraint to revisit.
