# 08 · Pull request lifecycle, re-review, data skills and publishing

How to take a review from a first pass to a merged pull request without letting a run write
anything, how to grade a re-review, how to ground an experiment or a data skill on a
`DataProvider`, and how to publish a run's page set. Every command below runs offline on the
emulator; the shapes are in
[../data-contract/06_pull-requests-and-publishing.md](../data-contract/06_pull-requests-and-publishing.md).

## 1. Review, then re-review after the author pushes

```bash
python -m adra run code_review --emulator-pr 101 --runs-dir runs
# note the run id printed on stderr, then review the author's second revision:
python -m adra run code_review --emulator-pr 101 --emulator-revision 2 --re-review <run_id> --runs-dir runs
```

The second report carries `## Re-review` with `### Resolved`, `### Still open` and `### New`.
Matching is by rubric id, file and the text at the location (never the line number alone), and
every prior finding is in exactly one bucket. A re-review of another pull request, or of a run
that is not in the runs directory, is refused.

In code:

```python
from adra.connectors.emulator import EmulatorRepo
from adra.run import PullRequestSource, run_skill

repo = EmulatorRepo()
first = run_skill("code_review", source=PullRequestSource(number=101, provider=repo))
repo.push_revision(101)
again = run_skill("code_review", source=PullRequestSource(number=101, provider=repo,
                                                         re_review_of=first.run_id))
print(again.record.final_decision, again.artifacts["review.md"])
```

## 2. Drafts are proposed; the caller posts them

A review of a pull request stores draft comments in `run.decided.drafts` (a summary, one draft
per finding at its file and line, and replies on the threads of a re-review). No skill calls a
write. The caller posts one draft through the store, which keeps the provider's ids in the
sidecar `runs/posts/<run_id>.jsonl` and leaves the sealed record unchanged:

```python
from adra.run import RunStore

store = RunStore("runs")
draft = store.drafts(first.run_id)[0]
posted = store.post_comment(first.run_id, draft.id, repo)   # a gated write on a real provider
```

The other writes (`vote`, `complete`, `set_auto_complete`, `create_pull_request`,
`link_work_item`, `create_issue`) are listed in `WRITE_OPERATIONS`. On Azure DevOps and GitHub
each needs `allow_external=True` and a credential, and the caller adds its own gate (identity
check, owner confirmation). An operation the platform does not have raises
`OperationUnsupported` with the provider and operation named.

## 3. Ground an experiment on a DataProvider

```bash
python -m adra run experiment --intake experiment.json --data emulator --runs-dir runs
```

with `experiment.json`:

```json
{"slug": "settlement-check", "question": "Are failed settlements rare?",
 "probes": [{"id": "p01", "sql": "SELECT status, COUNT(*) AS n FROM payments_settlement GROUP BY status"},
            {"id": "p02", "sql": "SELECT * FROM missing_ledger"}]}
```

The model may add probes from the question and the provider's schema (`m01`, ...). Every
probe runs only through the provider; `p02` fails and the pages show it as `FAILED` with the
provider's reason, never as zero rows. Without `--data` (or `Settings.data_provider`) the run
stops before grounding with `DataProviderMissing`.

## 4. Plan and publish the page set

```bash
python -m adra publish <run_id> --to wiki --plan-only --runs-dir runs   # read-only plan
python -m adra publish <run_id> --to wiki --runs-dir runs               # write it
```

The plan lists every page, asset and `.order` action; the publish writes the parent page
`<root>.md`, the folder `<root>/` (`v01.md`, `synthesis.md`, its `.order`), the CSV assets
under `.attachments/`, and appends the set's entries to the root `.order` only when that file
exists. A re-publish of a later version updates the set's own pages and appends; it never
reorders or removes an entry. `AzureDevOpsWikiPublisher` publishes the same plan to a
Git-backed wiki as one push, gated like every write; it reads the wiki's backing repository,
published branch and (for a code wiki) mapped folder from Wikis - Get before it plans.

## 5. The data skeleton skills

```bash
python -m adra run data_validation --data emulator
python -m adra run production_health --data emulator
python -m adra run cost_review --data emulator
python -m adra run example_production_health --data emulator --pack docs/contracts/examples/packs/example-review-pack
```

Each skeleton has a typed intake (an empty intake runs the generic example on the emulator's
seeded tables), grounds through registry tools that read the DataProvider, attacks its rubric
subset (`data_check_failed`, `job_run_failures`, `cost_threshold_exceeded`) and renders a report
with one row per check. A team specializes one with a playbook over the same tools; the example
pack has one per skeleton.
