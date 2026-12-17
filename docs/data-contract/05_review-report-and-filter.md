# 05 · The review report, the finding filter and the deterministic items

What a review run writes, how a finding can be dropped or downgraded without disappearing,
and the two deterministic checks that guard against silent removals.

Read order: 04, then **05**. Landing: [data-contract.md](./data-contract.md).

## The report

`review.md` (`code_review`) and `pr_verdict.md` (`pr_eval`) share one layout, rendered by
`adra/report.py`:

1. **Intended change**: the intake's declared intent (`intended_change.intent`, plus its
   `scope`); else the pull request title (`objective`), marked as such; else "No intended
   change was declared."
2. **Findings**: one table, sorted by severity (blocker, major, minor, nit), then id, then
   location:

   | Severity | ID | Location | Finding | Impact | Evidence | Source |
   |---|---|---|---|---|---|---|

   - `ID` is the rubric id (`language_leak`, `test_discoverability`, ...).
   - `Location` is `path:line` of the new file when the tool knows it; `repository` for a
     repository-level check (CI command, merge base, bundle validation, removed keys);
     `unlocated` when a code finding names no place.
   - `Impact` is the rubric item's impact sentence (or the model's, for a semantic finding).
   - `Evidence` is cut at 240 characters; cells escape `|`.
   - `Source` is `deterministic (<tool>)`, `semantic (critic)` or `semantic (model)`.
3. **Filtered findings**: every finding the filter acted on:

   | Action | ID | Location | Finding | Reason | Origin |
   |---|---|---|---|---|---|

The report is deterministic: the same record renders the same bytes.

## The finding filter

`adra/filters.py` runs inside the critic node, after the deterministic and semantic passes
and before the verdict decides. Each finding goes through, in order:

1. **Disabled items**: a finding of an item a pack disabled is dropped, origin
   `<pack>:rubric/<file>`.
2. **Pack filter rules** (`filters.yaml`): the first rule whose `match` fits (`rubric_ids`,
   `paths` against the location's path, `text` against message and evidence) acts: `drop`,
   or `downgrade` to the rule's `to` severity, origin `<pack>:filters.yaml#<rule id>`.
3. **Intent declarations** (the intake's `intended_change.intended`, each with `rubric_id`,
   `path` or `text`, and a `reason`): only when no pack rule acted, a blocking finding that
   matches is downgraded to minor, origin `intake:intended_change`.

Two protections hold for a **deterministic BLOCKER** (a blocker raised by a deterministic
item):

- A pack rule drops or downgrades it only when the rule's `match.rubric_ids` names its id; a
  rule that matches by path or text alone is recorded as `refused` and the blocker stays.
- An intent declaration never silences it: the attempt is recorded as `refused` and the
  blocker stays.

Every action, `refused` included, is in `critic.verdict.filtered` (with the original and new
severity) and in the report's filtered table. Nothing is removed from the record.

## The deterministic items

### Language scan of added lines

The scan reads only the added lines of a diff and locates each finding at `path:line`; see
[../guides/06_rules-packs-and-playbooks.md](../guides/06_rules-packs-and-playbooks.md) for
the policy, the artifact kinds and the leak patterns.

### Deletion scan (`deletion_scan`)

Run by `code_review` on every diff and available to playbooks. It raises
`destructive_deletions` (BLOCKER) for:

- a deleted file (`deleted file mode` or `+++ /dev/null`), evidence `deleted file: <path>`;
- a `DROP TABLE`, `DROP VIEW`, `DROP SCHEMA`, `DROP DATABASE` or `TRUNCATE` statement on an
  added line, evidence `dropped <kind>: <line>` or `truncated table: <line>`, at `path:line`;
- a removed public `def`, `class` or `function` that the diff does not add back, evidence
  `removed public <kind>: <name>`, at `path:line`.

### Removed keys (`removed_keys`)

Run by `pr_eval` when the intake carries file revisions or the diff removes lines, and
available to playbooks. It compares the keys of configuration files before and after
(YAML-like indentation sections and JSON objects, nested keys as `a.b`) and raises
`over_deletion_regression` (BLOCKER) at `path:line` for each key that disappeared; a key
moved within the file is not a removal, and the children of a removed parent are reported
once, with the parent. A key the intake lists in `intended_change.removed_keys`
(`"path:key"`) is reported as MINOR with the declaration as evidence, so the intended removal
stays visible.

## See also

- [03_run-record.md](./03_run-record.md) · the record the report is rendered from.
- [../run-api.md](../run-api.md) · the `critic.verdict` payload with `filtered`.
- [../adr/ADR-0005-blocking-critic-and-escalation.md](../adr/ADR-0005-blocking-critic-and-escalation.md)
  · the blocking critic and its 2026-12-17 amendment.
