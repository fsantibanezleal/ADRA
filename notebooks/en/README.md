# ADRA notebooks (English)

Ten worked lessons, one question each. Every notebook runs ADRA's methods through the published package (`adra[context]==0.8.0`) on ADRA's public data and reads its own figures and numbers. The Spanish tree (`../es/`) holds the same notebooks under the same paths.

Levels: 1 is a first contact with a part of the tool; 2 runs one method step by step; 3 sets a method against its alternatives on the same data; 4 measures ADRA's own method against its acceptance criterion.

| Topic | Level 1 | Level 2 | Level 3 | Level 4 |
|---|---|---|---|---|
| `01-getting-started` | [`01-first-review-run`](01-getting-started/01-first-review-run.ipynb) | [`02-review-loop-and-run-record`](01-getting-started/02-review-loop-and-run-record.ipynb) | No level 3: the review loop has no published reference implementation that runs offline on the emulator, and its research lineage needs a chat model to compare against | none |
| `02-rule-selection` | [`01-rules-in-scope`](02-rule-selection/01-rules-in-scope.ipynb) | [`02-scope-decision-table`](02-rule-selection/02-scope-decision-table.ipynb) | [`03-hybrid-retrieval-compared`](02-rule-selection/03-hybrid-retrieval-compared.ipynb) | [`04-conformal-selection`](02-rule-selection/04-conformal-selection.ipynb) |
| `03-plan-gate` | [`01-plans-and-orders`](03-plan-gate/01-plans-and-orders.ipynb) | [`02-predicates-and-conformance`](03-plan-gate/02-predicates-and-conformance.ipynb) | [`03-runtime-rules-and-verifiers-compared`](03-plan-gate/03-runtime-rules-and-verifiers-compared.ipynb) | [`04-plan-gate-measured`](03-plan-gate/04-plan-gate-measured.ipynb) |

## What each notebook answers

| Notebook | Question |
|---|---|
| `01-getting-started/01-first-review-run` | What does ADRA do with a pull request when it runs offline, and what does a run leave behind for a reader? |
| `01-getting-started/02-review-loop-and-run-record` | How does each stage of a review run move a pull request toward a decision, and how can a reader later prove that the record was not changed? |
| `02-rule-selection/01-rules-in-scope` | Which rules of a team's rule book apply to one engineering task, and what would it cost an agent to load the whole book instead of choosing? |
| `02-rule-selection/02-scope-decision-table` | How does the scope decision table turn a task's scope fields into a mandatory set and a ranked list, and what happens when the budget or the query is not enough? |
| `02-rule-selection/03-hybrid-retrieval-compared` | Does ranking rules by the task's text, with BM25, dense embeddings and reciprocal rank fusion over the scope layer, find the rules the scope table misses, and at what token cost? |
| `02-rule-selection/04-conformal-selection` | How deep must the selection go to miss at most a chosen fraction of a task's applicable rules, and what does ADRA deliver when that set does not fit the budget? |
| `03-plan-gate/01-plans-and-orders` | What does it take for an agent's plan to be approved before its first tool call, and which of its steps does the gate refuse? |
| `03-plan-gate/02-predicates-and-conformance` | When a step or a call leaves part of its target unknown, how does the gate decide whether a compiled rule applies, and which calls of an approved plan does execution still refuse? |
| `03-plan-gate/03-runtime-rules-and-verifiers-compared` | On ADRA's 360 scenarios, how do the published per-call checks (runtime rules and a model verifier) and a review after the work catch rule violations, and what does each refuse in exchange? |
| `03-plan-gate/04-plan-gate-measured` | On ADRA's 360 scenarios, how many rule violations does gating the plan before the first call prevent compared with checking each call against runtime rules, and how much compliant work does it refuse in exchange? |

## Running them

Build the notebook environment with `scripts/setup.ps1 -Notebooks` (Windows) or `scripts/setup.sh --notebooks` (Linux, macOS), then run `python scripts/run_notebooks.py` from the repository root: every notebook executes top to bottom in a fresh kernel. `python scripts/check_notebooks.py` runs the static gates. The notebooks that rank rules with the dense model download it (about 1 GB) on first use, into the folder named by `ADRA_CONTEXT_MODEL_CACHE` when it is set.
