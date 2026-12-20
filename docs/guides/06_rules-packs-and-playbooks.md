# 06 · Rules packs, playbooks and skill registration

A team adapts ADRA to its own rules with **data**: a rules pack. A pack overrides or adds
rubric items, replaces role prompts, adds review standards, sets the language policy, filters
findings and declares new review flows (playbooks). The engine code does not change.

Read order: 05, then **06**, then 07. Landing: [guides.md](./guides.md).

## Use a pack

```bash
python -m adra run code_review --emulator-pr 101 \
    --pack docs/contracts/examples/packs/example-review-pack
```

From code, `Settings(rules_packs=[path, ...], playbook_dirs=[path, ...])`; `--pack` and
`--playbooks` repeat. Packs load in order and a later pack wins where two packs set the same
item. When `ADRA_CLIENT_DIR` points at a folder that holds a `pack.yaml`, that folder is
loaded first; a folder without one stays a plain standards suite (ADR-0007, amendment
2026-12-17).

Every pack is read **once**, when the `Settings` are built, into a merged `RuleSet` carried by
the run's settings. A run never reads the pack folder, so editing a pack during a run changes
nothing for that run. An invalid pack is refused before any run starts, with the file and the
first validation error in the message, and no record is written.

## The layout (`adra-rules-pack` 1.0.0)

The schema is `docs/contracts/adra-rules-pack.schema.json` (JSON Schema draft 2020-12),
generated from `adra/rules_pack.py` by `python scripts/export_pack_schema.py`; `--check`
fails when the file is stale or an example pack no longer validates and loads.

| Path | Content |
|---|---|
| `pack.yaml` | required: `name`, `version` (semantic), `description` |
| `rubric/*.yaml` | `items:` each an override (`id` of a built-in item plus the fields to change), a disable (`id`, `disabled: true`) or a new **semantic** item (`id`, `title`, `severity`, `category`, `kind: semantic`, `applies_to`, `method`, `impact`) |
| `prompts/<role>.md` | replaces a role prompt (for example `critic.md`) |
| `standards/*.md` | review standards appended to the critic's system text |
| `language.yaml` | `kind_globs`, `rules` (per path or artifact kind: allowed languages, leak check), `leak_patterns` |
| `filters.yaml` | `rules:` each with `id`, `match` (`rubric_ids`, `paths`, `text`), `action` (`drop`, or `downgrade` with `to`) and a required `reason` |
| `playbooks/*.yaml` | declarative skills (below) |

A pack may not add a deterministic item or change an item's kind: a deterministic item needs
a check in code (ADR-0004, amendment 2026-12-17).

## What a pack can never do

- **Run code.** YAML is read with the safe loader, so a `!!python` tag is refused; a file
  outside the layout (for example `hooks/install.py`), a link and an oversized file are
  refused.
- **Read a secret.** A value shaped like a credential (an API key prefix, a private key
  block, a token) is refused, and `${VAR}` stays literal text; nothing is expanded from the
  environment.
- **Disappear from the record.** `run.started.rules` lists the packs and every rubric,
  prompt, standard, language, filter and playbook item with its origin (`built-in` or
  `pack:file`).

## The example packs

`docs/contracts/examples/packs/example-review-pack/` exercises every part of the layout:

- `rubric/team-overrides.yaml`: `swallowed_error` raised to blocker, `minimum_functional`
  disabled, a new semantic item `rollback_named`.
- `prompts/critic.md` and `standards/review-standard.md`.
- `language.yaml`: Spanish allowed under `docs/es/**` and in `ui-string` files under
  `**/locales/**`; one extra leak pattern.
- `filters.yaml`: `test_discoverability` on `**/*_test.py` downgraded to minor, with the
  reason that the team's CI runs pytest.
- `playbooks/dependency_review.yaml`: the playbook below.

`docs/contracts/examples/packs/example-minimal-pack/` is the smallest valid pack: a manifest
and one disabled item.

## Language policy

The language scan reads **added lines only**: context lines and removed lines never raise a
finding, so a Spanish line that already existed in a file does not block a change. Each added
line is classified into an artifact kind (`code`, `comment`, `doc`, `commit`, `wiki`,
`ui-string`) from the policy's `kind_globs`, the file type, and the comment prefix. The
default rule is English only with the leak check on; a pack rule that matches the path or the
kind wins. Leak patterns are configurable: the defaults (`co_authored_by`, `assistant_name`,
`vendor_name`, `generated_with_ai`, `as_an_ai`) are merged with the pack's patterns. Each
finding is located at `path:line` of the new file.

## Playbooks

A playbook is a review flow declared as data and run as a skill through the same loop
(plan, ground, generate, critic, finalize):

```yaml
name: dependency_review
version: 1.0.0
intake:                       # JSON Schema; the run fails with the message on a mismatch
  type: object
  required: [diff]
  properties: {diff: {type: string}, intended_change: {type: object}}
ground:                       # deterministic steps from the tool registry
  - {name: lang_scan, tool: lang_scan_diff, args: {diff: $intake.diff}}
  - {name: deletion_scan, tool: deletion_scan, args: {diff: $intake.diff}}
  - name: removed_keys
    tool: removed_keys
    args: {diff: $intake.diff, allowed: $intake.intended_change.removed_keys}
rubric: [language_leak, destructive_deletions, over_deletion_regression, contract_drift,
         rollback_named]
prompt: You review a dependency change.
artifacts:
  dependency_review.md: "# {{skill}} ({{decision}})\n\n{{intended_change}}\n\n{{findings}}"
```

- `tool` names come from `adra/tools/registry.py` (`lang_scan`, `lang_scan_diff`,
  `test_discovery`, `ci_command`, `merge_base_health`, `bundle_validate`, `deletion_scan`,
  `removed_keys`, `engineering_scan`, and the data tools `data_row_count`, `data_null_check`,
  `data_unique_check`, `data_range_check`, `data_freshness`, `job_runs_health`,
  `cost_by_resource`); `$intake.a.b` reads a value of the intake. A data tool reads the run's
  DataProvider (`Settings.data_provider`, CLI `--data`), never a value of the playbook; a
  playbook with a data step and no DataProvider stops at plan with `DataProviderMissing`
  (added 2026-12-17). The example pack has one playbook per skeleton data skill
  (`example_data_validation`, `example_production_health`, `example_cost_review`).
- `rubric` restricts the critic to those ids (built-in or added by a pack).
- Templates take `{{skill}}`, `{{decision}}`, `{{summary}}`, `{{intended_change}}`,
  `{{findings}}` and `{{filtered}}`.
- An unknown tool, rubric id or template field is refused when the pack loads.
- The run's `skill_origin` is `playbook <pack>:<file>`; the generate call is tagged
  `playbook` in `model.call`.

Run the example playbook with an intake file:

```bash
python -m adra run dependency_review --intake intake.json \
    --pack docs/contracts/examples/packs/example-review-pack
```

## Skills from other packages

A package registers a skill through the `adra.skills` entry-point group:

```toml
[project.entry-points."adra.skills"]
my_review = "my_package.skills:MyReviewSkill"
```

The entry point resolves to a `Skill` instance, class or factory. At runtime,
`adra.skills.register_skill(name, skill)` does the same and `registered()` reports every name
with its origin. The six built-in names (`code_review`, `pr_eval`, `experiment`, `improve`,
`document`, `decide`) cannot be replaced: a second definition of any name, including a
playbook named like a built-in or two packs declaring the same playbook, raises
`SkillConflict` naming both origins. An unknown skill name fails with the list of available
names.

## See also

- [07_model-catalog.md](./07_model-catalog.md) · the model catalog and role defaults.
- [../data-contract/05_review-report-and-filter.md](../data-contract/05_review-report-and-filter.md)
  · the report table, the finding filter and the deterministic items.
- [04_retarget-a-client.md](./04_retarget-a-client.md) · the standards suite a pack complements.
