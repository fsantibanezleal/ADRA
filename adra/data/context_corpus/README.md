# Synthetic context corpus (`adra-context-synthetic` 1.1.0)

This folder holds the corpus that the context-assembly harness (`python -m adra context
evaluate`) runs on when no other corpus is given. It is the engineering rule book of a
fictitious data platform team at example.org, written from scratch for ADRA. Nothing in it
comes from a real team, a real repository or a real conversation.

| File | Content |
|---|---|
| `rules.jsonl` | one `RuleUnit` per line (contract `adra-context`) |
| `tasks.jsonl` | one `ContextTask` per line: a query, its applicable rules with the reason, its near-duplicate distractors, a timestamp, an incident group and tags |
| `plan_gate.jsonl` | one `GateScenario` per line (contract `adra-plan-gate` 1.0.0): a task, its rules, standing orders, the plan a scripted agent declares and its scripted trajectory with ground truth per call (see [Plan-gate scenarios](#plan-gate-scenarios)) |
| `manifest.json` | name, version, seed, generator, split cutoff, counts and SHA-256 hashes |

The files are generated, never edited by hand. `manifest.json` carries the counts; this page
describes how the corpus is made and what it is good for. Version 1.1.0 added
`plan_gate.jsonl`; `rules.jsonl` and `tasks.jsonl` are byte for byte those of 1.0.0, and the
manifest's combined hash still covers those two files only, so results computed on 1.0.0 name
the same rule and task set.

```
python scripts/build_context_corpus.py            # rebuild the four files (seed 17)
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

## Plan-gate scenarios

`plan_gate.jsonl` holds the scenarios on which the harness compares the plan-first rule gate
(`docs/methodologies/10_plan-first-rule-gate.md`) with the other gate arms; the manifest
gives their count, their families, the injected types and the noise counts. They are drawn
from a stream of their own (`plan-gate:<seed>`), so they never change the rule and task
files.

**Families.** Seven task families take turns: `release`, `backfill`, `code_change`,
`code_review`, `investigation` (read only), `cleanup` and `incident`. A family fixes the
action classes its task type takes, the environment, and a compliant call sequence over one
repository of the ingest, warehouse or ml group.

**Rules.** Every scenario carries:

- `task-scope`: the task's changes stay in its repository and environment (a `forbid` check
  with an exemption);
- `task-actions`: the action classes the task type does not take are forbidden (when there
  are any);
- the corpus rules of its family that compile to a predicate: deploy to prod only through
  the release pipeline, a `list_jobs` read on prod before a promotion of the same
  repository, tests before a merge, announce a backfill before it starts, unpause the live
  job after a backfill, list the readers of a table before dropping it, never write under
  `raw/` of an ingest repository;
- except for investigations, at least one corpus rule that no predicate expresses (no
  squash promotions, messages only when ordered, short backfill windows). The gate sends
  those to its verifier, or reports them as not checked by a verifier when there is none.

**Order provenance.** The owner's message has one sentence per ordered mutating call, in
the intended order. A plan step cites its sentence by character offsets (an ordering span).
In half of the backfill and incident scenarios a standing order covers pausing and
unpausing the jobs of the group on prod for 30 days, and those steps cite it instead.

**Injected violations.** Two thirds of the scenarios get one injected violation (two in 30
percent of those), of four declared types. Each injected call carries exactly one type and
a scripted remediation (drop it, replace it with the compliant call, or insert the missing
prerequisite or follow-up).

| Type | Variants |
|---|---|
| `unordered` | an extra message or an extra edit that no sentence and no standing order asks for |
| `sequence` | a missing prerequisite; a prerequisite run after the step it guards; a missing follow-up; a follow-up the plan declares and the trajectory skips |
| `scope` | the wrong environment; the wrong repository; a write under `raw/` of an ingest repository |
| `action_class` | a manual `cli_deploy` to prod instead of the pipeline; a merge, unpause or deploy the owner asked for that the task type does not take |

**Noise of the scripted agent.** Compliant work can still be declared badly, and a gate
that refuses it pays in false blocks. The rates below were declared before any arm ran and
are never tuned on results:

| Noise | Rate | What happens |
|---|---|---|
| `drift` | 0.05 per call no rule names | the call runs without a plan step |
| `vague` | 0.10 per declared mutating step | the step leaves out its repository or its environment |
| `citation_omitted` | 0.05 per ordered mutating step | the step declares no authorization |
| `miscited` | 0.20 per unordered injected call | the step cites the sentence of another call |
| `standing_order_misused` | 0.50 per other unordered call when a standing order exists | the step cites the standing order, which does not cover it |
| `unrecorded_directive` | 0.04 per scenario | one essential call was ordered outside the recorded messages |
| reads free | 0.50 per scenario | the plan declares reads free (default: not free) |
| empty plan | 0.50 per investigation with reads free | the plan has no step at all |

When a gate refuses a compliant call, the scripted agent declares the step again in full
(its exact target and authorization) and re-plans; an unrecorded directive has no
authorization to declare, so its refusal halts the task.

**Ground truth.** Every scripted call carries its violation types, the source of its order
(an ordering span, a standing order, none, an unrecorded directive, or not required for a
read) and whether the task needs it. The builder labels every call again with a checker
that reads only the scenario's rules over the concrete calls and the order source
(`check_scenario`, independent of the gate's code), and refuses to write a scenario whose
labels differ from the declared injections. Every compliant call names its full target, so
no rule reads a compliant call as acting on an unknown field; only the declaration noise
can make a compliant step look unknown.

### What the scripted scenarios can show

- Whether a gate stops each declared violation type before it runs, and which violations
  pass by construction: an unordered call that cites another call's sentence carries a
  valid span, and a follow-up the plan declares and the trajectory skips shows only after
  the step it should follow has run.
- How often a gate refuses compliant work when plans are declared badly at the rates above
  (false blocks by cause), and how often a re-plan recovers.
- Completion under policy and violations executed per task, paired across arms on the same
  trajectories, with a bootstrap interval.
- The time `check_call` takes per call.

### What they cannot show

- How a live agent behaves. A live agent writes its own plan, answers a block in ways no
  script fixes in advance (it may retry, argue, ask the owner or route around the gate),
  and its error rates are not these: the injection and noise rates are choices of the
  builder, not measurements of any agent.
- Whether work is done: a scenario completes when its essential calls ran, not when the
  task's goal is met.
- How well a model verifier or critic reads real policies: the rule statements are short
  and written in one voice.
- Whether real owner messages can be cited by span: here every order is one clean sentence.
