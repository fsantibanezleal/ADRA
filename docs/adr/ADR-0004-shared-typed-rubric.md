# ADR-0004 · One shared, typed rubric for all adversarial criteria

**Status:** Accepted

## Context
If the criteria the deterministic checks enforce and the criteria the critic prompt asks the
LLM to attack live in two places, they drift. "What we check" must be single-sourced.

## Decision
All adversarial criteria are typed `RubricItem` data in `adra/rubric.py` (id, severity,
category, `kind` = deterministic|semantic, `applies_to`, method, originating incident). The
deterministic critic enforces the `deterministic` items; the same rubric is rendered into the
critic's prompt for the `semantic` items.

## Consequences
- Code and prompt cannot diverge; criteria are version-controlled and explainable.
- Each item is traceable to the (illustrative) incident case it encodes.
- Adding a criterion is one data entry (+ a check, if deterministic).

## Amendment 2026-12-17 (issue 38): rules packs extend the rubric as data
`adra/rubric.py` stays the single source of the built-in items (27, each now with an
`impact` sentence for the report). A rules pack (`adra-rules-pack` 1.0.0, `adra/rules_pack.py`)
may override an item's severity or applicability, disable it, or add a new **semantic** item;
it may not add a deterministic item or change an item's kind, because a deterministic item
needs a check in code. The packs are merged once, when `Settings` are built, into a `RuleSet`
that rides on the run's settings; `rubric.get`, `rubric.find`, `rubric.for_skill` and
`rubric.prompt_block` answer from it inside a run, so the deterministic critic and the critic
prompt still read one source. The record's `run.started.rules` lists every item with its
origin (`built-in` or `pack:file`). A disabled item is not silent: a finding it would have
raised is kept as a filtered finding with the pack that disabled it.
