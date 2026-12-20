# ADR-0006 · Immutable provenance run record

**Status:** Accepted

## Context
Documentation generated from memory drifts. Auditability and the `document` skill both need a
single, factual source of what happened in a run.

## Decision
Every run writes an immutable, append-only `RunRecord` (`adra/provenance.py`): `run_id`,
skill, intake, each step (inputs · tool evidence · critic verdicts), the final decision, and
the artifacts. The `document` skill renders documentation **from the record**, not from
memory. Aligns with internal-algorithmic-auditing, model-card, and W3C-PROV practice.

## Consequences
- Technical / operational / functional history all trace back to one auditable artifact.
- Runs are replayable and diffable; nothing self-reported is taken on faith.

## Amendment 2026-12-17 (issue 38): rules provenance and filtered findings
`adra-run` 1.1.0 adds, additively: `run.started.rules` (the packs and every rubric, prompt,
standard, language, filter and playbook item with its origin), `run.started.skill_origin`
(built-in, entry point or the playbook file), `critic.verdict.filtered` (each filtered finding
with its action, reason, origin and the severity before and after) and `impact` on every
finding. A filtered finding never disappears: it is in the record and in the report's
filtered table.

## Amendment 2026-12-17 (issue 40): final findings, drafts, re-review, page sets, posts
`adra-run` 1.2.0 adds, additively: `FindingRecord.fingerprint`, and on `run.decided` the final
finding set with fingerprints (`findings`), the draft comments a review proposes (`drafts`),
the re-review buckets (`re_review`) and the page set (`page_set`). A run never posts or
publishes. When a caller posts a draft (`RunStore.post_comment`), the provider's ids go to the
sidecar `<runs_dir>/posts/<run_id>.jsonl`, one `PostedComment` per line; the sealed record is
never reopened or rewritten, and `RunStore.list` ignores the `posts/` folder.
