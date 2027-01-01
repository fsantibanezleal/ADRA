# Core pipelines

ADRA has two pipelines, and both live in the `adra` package; this folder holds no code.

## The review run

A run takes one skill (a built-in such as `code_review` or `pr_eval`, a skill registered through the `adra.skills`
entry points, or a playbook from a rules pack) through a fixed sequence of stages. The loop is `RunHandle._loop` in `adra/run.py`; each stage calls the skill's own
implementation under `adra/skills/`, and every stage emits typed events into the run record (`adra/events.py`).

| Stage | What it does | Module |
|---|---|---|
| `intake` | reads the pull request through its connector when the run has a source, after a health probe | `adra/run.py`, `adra/connectors/` |
| `plan` | the skill's plan, from the `plan` model role | `adra/skills/<skill>.py` |
| `ground` | the deterministic tool steps (for a code review: the language scan of the added lines, test discovery, the deletion scan and the exact CI command) | `adra/skills/<skill>.py`, `adra/tools/` |
| `generate` | the draft, from the `generate` model role | `adra/skills/<skill>.py` |
| `critic` | the blocking adversarial critic over the draft and the grounding | `adra/critic.py` |
| `revise` | a revision of the draft against the critic's blocking findings, up to `max_rounds` (default 3) | `adra/skills/<skill>.py` |
| `finalize` | the artifacts, the final findings and, for a pull request, the draft comments | `adra/skills/<skill>.py`, `adra/run.py` |

The run is `accepted` when the critic is clean. It escalates when every blocking finding comes from deterministic
grounding (no revision can clear it) or when blocking findings remain after `max_rounds`. Start one with
`python -m adra run code_review --emulator-pr 101 --runs-dir runs`; the run API is described in
[../app/README.md](../app/README.md).

## The context evaluation harness

`adra/context/evaluate.py` measures the context-assembly methods (rule selection and the plan gate with its
comparators) on a corpus, with paired bootstrap intervals, and evaluates the acceptance criteria of the design
document.

```bash
python -m adra context evaluate --out results.json                     # every arm, bundled corpus, seed 17
python -m adra context evaluate --out results.json --arms ungated,agentspec_runtime,plan_gate
python scripts/build_context_corpus.py            # rebuild the bundled corpus (seed 17)
python scripts/build_context_corpus.py --check    # exit 1 when a committed corpus file differs
```

The bundled corpus is `adra/data/context_corpus/` ([../data/README.md](../data/README.md)); the current committed
results are `docs/results/context/synthetic-1.1.0-r2.json` and `.md`. An arm that needs a chat model and has none
configured is recorded as not run, with the reason, never measured on the offline mock provider.
