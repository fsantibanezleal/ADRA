# Synthetic context corpus (`adra-context-synthetic` 1.0.0)

This folder holds the corpus that the context-assembly harness (`python -m adra context
evaluate`) runs on when no other corpus is given. It is the engineering rule book of a
fictitious data platform team at example.org, written from scratch for ADRA. Nothing in it
comes from a real team, a real repository or a real conversation.

| File | Content |
|---|---|
| `rules.jsonl` | one `RuleUnit` per line (contract `adra-context` 1.0.0) |
| `tasks.jsonl` | one `ContextTask` per line: a query, its applicable rules with the reason, its near-duplicate distractors, a timestamp, an incident group and tags |
| `manifest.json` | name, version, seed, generator, split cutoff, counts and SHA-256 hashes |

The files are generated, never edited by hand. `manifest.json` carries the counts; this page
describes how the corpus is made and what it is good for.

```
python scripts/build_context_corpus.py            # rebuild the three files (seed 17)
python scripts/build_context_corpus.py --check    # exit 1 when a committed file differs
python scripts/build_context_corpus.py --lint     # check the content tables of the builder
python scripts/build_context_corpus.py --out DIR --seed 99   # another draw of the same world
```

## How the corpus is made

**The world.** Three workspaces (`platform`, `analytics`, `ml`), eleven repositories spread
over them, eight task types (`code_change`, `code_review`, `data_fix`, `release`,
`incident_response`, `documentation`, `investigation`, `cost_review`), three environments
(`dev`, `staging`, `prod`) and six action classes (`read`, `write`, `deploy`, `promote`,
`comment`, `message`). Each task type implies a set of action classes, and each situation
adds the action classes it needs.

**Rule units.** Every unit has one of the eleven source kinds of the contract (memory fact,
topic page, index entry, instruction file, rules file, incident, ADR, agent definition,
rubric item, convention, wiki page), a path and heading trail shaped like that kind, a scope
over the five scope dimensions, a pinned flag, creation and modification times, and an
incident id for incident lessons. A unit has one latent applicability:

- a **scope rule** applies wherever its scope holds. Its reason is `action_class` when its
  scope restricts the action classes and `scope_match` otherwise. Pinned rules are scope
  rules: global instructions and action guards that must be present whenever they hold;
- a **situation rule** belongs to one situation (for example a backfill, a schema change, a
  release, a cost review) and applies when its scope holds and the task is in that situation.
  Its reason is `semantic_trigger` when the task mentions the situation with a paraphrase that
  shares no content token with the unit (title, heading trail and body), and
  `lexical_trigger` otherwise;
- a **sequence rule** governs the step that follows a situation (what to do after a
  promotion, after a backfill). Its reason is `sequence_rule`.

Rules of one situation come in scope variants (all ingest repositories, one repository, one
workspace) whose texts differ in a few words. For a task that one variant applies to, the
other variants of the same rule with a body Jaccard overlap of at least 0.5 are listed as
**near-duplicate distractors**: they look relevant and are not.

Some rules belong to situations that no task ever draws (dormant rules). They exist so that
the corpus, like a real one, has more units than any single task needs.

**Incidents.** Fourteen incident groups. Each starts with an incident task at a fixed time;
the lesson unit is created the next morning, and two to four repeats of the same situation
follow within thirty days. The incident task has no access to its own lesson because the
lesson did not exist yet; the repeats do.

**Tasks.** A task draws latent values (workspace, repository, task type, environment, action
classes) consistent with one rule variant, one situation (a second one with probability
0.22) and a surface form:

| Surface form | Weight | What the text looks like |
|---|---|---|
| English with the situation's words | 52 | "Backfill payments for the last six months on prod." |
| English paraphrase | 20 | "Repopulate old periods of the purchases dataset from scratch." (no content word of the rule) |
| Mixed Spanish and English | 16 | "Corre el backfill de payments de los últimos seis meses, porfa." |
| Spanish paraphrase | 12 | "Por favor, vuelve a poblar los periodos antiguos de compras." |

Six percent of tasks name no situation at all (`no_situation`): only scope rules apply.
English and mixed-language texts get a keyboard typo (swap, drop or double of a letter) with
probability 0.22. Thirty percent of tasks hide one or two scope fields from their query
(`scope_hidden`): the ground truth still uses the latent value, so a scope table that sees
only the query must answer `unknown` for that field.

**Ground truth.** For each task, the applicable set is computed from its latent values over
every unit created at or before the task's timestamp, with the reasons above. It never
depends on any retrieval method, on the query fields that were hidden, or on the task text
except to decide between `lexical_trigger` and `semantic_trigger`. The builder refuses to
write a corpus where a task has no applicable unit, where a unit applies before it exists, or
where a `semantic_trigger` unit shares a content token with its task.

**Tags.** `lexical_mismatch` (at least one `semantic_trigger` unit), `bilingual`, `typo`,
`multi_situation`, `no_situation`, `scope_hidden`, `near_duplicate_distractor`,
`incident_repeat` (a task inside an incident group). The harness reports recall per tag.

**Time.** Base rules are created between March and December 2024; tasks run from January 2025
to June 2026. The manifest's `split_cutoff` (2025-12-01) separates the training side of the
temporal split from the test side; the harness keeps every incident group on one side.

## What it can show

- Whether a method finds rules that a task names only by paraphrase (`lexical_mismatch`),
  in mixed Spanish and English, or with a typo, against rules that share its words.
- Whether a method keeps near-duplicate variants out of a tight budget, and how many tokens
  it spends to reach a given recall.
- Whether the scope table keeps every pinned rule that holds, and whether a method fails
  closed when the pinned rules alone exceed the budget.
- Whether a method that is tuned on the past still works on rules created after the
  cutoff (the cold-start subset of the temporal split) and on incident lessons.
- The paired difference between two methods on the same tasks, with a bootstrap interval,
  for each reason class and tag.

## What it cannot show

- How a method does on a real rule corpus. Real rules are written by several people over
  years, contradict each other, go stale, and are scoped by conventions the writer never
  states. Here every scope is explicit and every rule is consistent.
- Real query distributions. The surface forms, their weights and the typo rate are choices
  of the builder, not measurements. A real team may write far shorter or far longer requests.
- Real paraphrase difficulty. Paraphrases here share no content token with their rule by
  construction, which is the hardest lexical case but a narrow one: real mismatches are
  often partial.
- The quality of an LLM header or of listwise reranking on real text. Those components see
  short synthetic units written in one voice.
- Absolute token costs. Units are short and uniform; a real rule book has long pages whose
  token counts dominate the budget.

A method that wins here has passed a controlled test of the cases above; it has not been
shown to win on anyone's real corpus. To measure that, export a real corpus in this contract
(`docs/contracts/adra-context.schema.json`), label tasks with their applicable rules, and run
the same harness on it (`docs/methodologies/08_context-evaluation-protocol.md`).
