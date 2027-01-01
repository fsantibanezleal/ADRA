# Data

ADRA's public data is all synthetic, written from scratch for ADRA, and published under the repository's Apache-2.0
licence; no third-party dataset is used. This folder holds no files: the data ships inside the `adra` package, so a
`pip install adra` carries it, and the results computed on it are committed under `docs/results/`.

| Data | Where it lives | What it is |
|---|---|---|
| Synthetic context corpus | `adra/data/context_corpus/rules.jsonl`, `tasks.jsonl`, `manifest.json` | the rule book of a fictitious data platform team (contract `adra-context`), with tasks, their applicable rules and near-duplicate distractors; `adra-context-synthetic` 1.1.0 |
| Plan-gate scenarios | `adra/data/context_corpus/plan_gate.jsonl` | 360 scenarios (contract `adra-plan-gate` 1.0.0): a task, its rules, standing orders, the plan a scripted agent declares and its trajectory with ground truth per call |
| Emulator data | `adra/connectors/emulator.py` | synthetic pull requests with planted, deterministically catchable flaws, and a seeded SQLite warehouse for the experiment and data skills |
| Recorded responses | `adra/llm.py` (`_CANNED`) | the offline mock provider's node-keyed canned answers, which let every run execute with no key |
| Synthetic client | `adra/clients/synthetic/northwind/` | a fictitious client's ADRs, conventions and cases |
| Model catalog | `adra/data/models.json` | the model catalog `python -m adra models` prints |

The corpus is generated, never edited by hand: `python scripts/build_context_corpus.py` rebuilds it (seed 17) and
`--check` fails when a committed file differs. How it is made is documented in
[../adra/data/context_corpus/README.md](../adra/data/context_corpus/README.md).

## Committed results

`docs/results/context/synthetic-1.0.0.json` and `.md`, `synthetic-1.1.0.json` and `.md`, and `synthetic-1.1.0-r2.json`
and `.md` hold the evaluation harness's results on the two corpus versions (`python -m adra context evaluate`, see
[../data-pipeline/README.md](../data-pipeline/README.md)); `synthetic-1.1.0-r2` is the current run on the corpus 1.1.0,
after the correction of the plan gate's false-block count.
