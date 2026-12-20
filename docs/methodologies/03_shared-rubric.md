# 03 · The shared, typed rubric

`adra/rubric.py` is the **single source of the adversarial criteria**. Each criterion is a frozen
`RubricItem` (data, not code), and it is consumed in two places so "what we check" can never
diverge between the code and the prompt (ADR-0004; inspired by Constitutional AI's critique against
written principles).

Read order: 02 → **03** → 04. Landing: [methodologies.md](./methodologies.md).

## The `RubricItem` shape

```python
@dataclass(frozen=True)
class RubricItem:
    id: str            # stable id, e.g. "stale_merge_base"
    title: str
    severity: Severity # BLOCKER | MAJOR | MINOR | NIT
    category: str      # machine label shared with Finding
    kind: str          # "deterministic" (a tool/critic settles it) | "semantic" (LLM judges it)
    applies_to: tuple  # skills it applies to; empty == all skills (cross-cutting)
    method: str        # the operational check, also shown to the LLM
    incident: str      # the (anonymized, illustrative) incident case it encodes
```

Each item is **tied to an illustrative incident case** (`incident`), which keeps the rubric grounded in
concrete failures rather than abstract style preferences.

## Two consumers, one source (no drift)

![Shared rubric · checks and prompts](../images/rubric_sources.svg)

- **`deterministic_findings` / the critic's hard floor**: items with `kind == "deterministic"`
  are enforced **mechanically** (by a tool or by `critic.deterministic_attacks`). A tool builds
  its `Finding` text from the rubric (`RubricItem.to_finding`), so messages are single-sourced.
- **`prompt_block(skill)`**: renders the items applicable to a skill into the critic's system
  prompt, tagged `MUST-BLOCK` (blocking severity) or `FLAG`, with the learned incident. So the LLM
  pass attacks the *same* criteria the deterministic pass enforces.

`for_skill(skill, kind=None)` selects the applicable items (cross-cutting items, empty
`applies_to`, always included). This is the mechanism that makes "code and prompt can't drift" a
structural guarantee, not a discipline.

## The criteria (id → where it bites)

| id | severity · kind | applies to |
|---|---|---|
| `stale_merge_base` | MAJOR · deterministic | pr_eval |
| `destructive_deletions` | BLOCKER · deterministic | pr_eval, code_review |
| `dropped_bundle_resource` | BLOCKER · deterministic | pr_eval |
| `bundle_validate` | BLOCKER · deterministic | pr_eval |
| `exact_ci_repro` | MAJOR · deterministic | code_review, pr_eval |
| `zero_tests_no_data` | BLOCKER · deterministic | code_review |
| `test_discoverability` | MAJOR · deterministic | code_review |
| `unverified_claim` | MAJOR · deterministic | all |
| `unverifiable_no_access` | MAJOR · deterministic | experiment |
| `conclusion_beyond_evidence` | MAJOR · semantic | experiment |
| `convention_conformance` | MAJOR · semantic | pr_eval, improve |
| `contract_drift` | MAJOR · semantic | code_review, pr_eval |
| `swallowed_error` | MAJOR · semantic | code_review |
| `minimum_functional` | MINOR · semantic | improve, code_review |
| `blast_radius` | MAJOR · semantic | decide, pr_eval |
| `language_leak` | BLOCKER · deterministic | all |
| `overclaim_language` | MAJOR · semantic | document, code_review, experiment |

### Wave 2: engineering, model and data items (added 2026-12-17, I-23 and I-24)

The deterministic engineering items are settled by the `engineering_scan` tool
(`adra/tools/engineering_tools.py`) over the added lines of a diff, a step of `code_review` and
a registry tool for playbooks; the semantic ones reach the critic prompt. Each item has a test
that fires on a synthetic diff and stays quiet on a clean one (`tests/test_rubric_wave2.py`).
No existing id changed.

| id | severity · kind | applies to | what fires it |
|---|---|---|---|
| `schema_change_by_alter` | MAJOR · deterministic | code_review, pr_eval | an added `ALTER TABLE` statement |
| `timezone_naive_datetime` | MAJOR · deterministic | code_review, pr_eval | `datetime.now()` without a timezone, `datetime.utcnow()` or `datetime.utcfromtimestamp()` |
| `job_dependency_order` | MAJOR · semantic | code_review, pr_eval | a job that reads an output before the task that writes it |
| `schedule_change` | MINOR · deterministic | code_review, pr_eval | an added cron or schedule expression |
| `idempotent_write_key` | MAJOR · semantic | code_review, pr_eval | a write that appends again on a re-run instead of merging on a key |
| `personal_notification_recipient` | MAJOR · deterministic | code_review, pr_eval | a literal e-mail address in a notification block |
| `ignored_path_committed` | MINOR · deterministic | code_review, pr_eval | `.env`, `__pycache__`, `*.pyc`, `.venv` or `*.log` in the diff |
| `ci_time_margin` | MINOR · deterministic | code_review, pr_eval | CI duration within the margin of its timeout (`ci_duration_s`, `ci_timeout_s`) |
| `source_read_grant` | MAJOR · semantic | code_review, pr_eval | a new source table without the run identity's read grant checked |
| `model_leakage` | BLOCKER · semantic | code_review, pr_eval, experiment | a feature built from the target or from data after the prediction time |
| `temporal_split` | MAJOR · deterministic | code_review, pr_eval, experiment | `train_test_split(` without `shuffle=False` |
| `champion_gate` | MAJOR · semantic | code_review, pr_eval, experiment | a model promoted without beating the current champion on the same window |
| `drift_monitoring` | MINOR · semantic | code_review, pr_eval, experiment | a model shipped without an input or output drift check |
| `reproducibility_seed` | MINOR · deterministic | code_review, pr_eval, experiment | a random split or randomized estimator without `random_state` |
| `data_check_failed` | MAJOR · deterministic | data_validation | a declared data check that fails on the provider's data |
| `job_run_failures` | MAJOR · deterministic | production_health | failed runs, or runs over the duration factor times the median |
| `cost_threshold_exceeded` | MAJOR · deterministic | cost_review | the latest daily cost over the threshold times the recent median |

## Rubric ↔ client standards

Each item's `incident` references a **client standard** (`ADR-xxxx` / `CASE-xxxx`) in the active
client governance suite. The rubric references them by id; the prompts cite them. **Retargeting a
client** is `ADRA_CLIENT_DIR` + updating the incident references; no engine code changes
(ADR-0007). See [../use-cases/use-cases.md](../use-cases/use-cases.md) and
[../guides/04_retarget-a-client.md](../guides/04_retarget-a-client.md).

## What this IS and is NOT

- **IS** one typed, incident-grounded source of the criteria, consumed by both the deterministic
  checks and the critic prompt.
- **IS NOT** a static linter config. Deterministic items are enforced mechanically; semantic items
  are adversarially judged; both come from the same list.

## Extending

Add a `RubricItem` to `RUBRIC`. Semantic items are auto-injected into the critic prompt; for a
`deterministic` item, wire its check in `critic.deterministic_attacks` or a tool.

## References

Constitutional AI (Bai 2022, `arXiv:2212.08073`): critiquing against an explicit written set of
principles. See [../../refs/README.md](../../refs/README.md) §2.

## See also

- [01_adversarial-spine.md](./01_adversarial-spine.md) · [04_deterministic-first.md](./04_deterministic-first.md)
- [../adr/ADR-0004-shared-typed-rubric.md](../adr/ADR-0004-shared-typed-rubric.md)
- [../data-contract/04_missing-and-outlier-data.md](../data-contract/04_missing-and-outlier-data.md):
  how the gating items handle missing/outlier inputs.
