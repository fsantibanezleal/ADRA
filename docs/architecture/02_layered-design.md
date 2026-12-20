# 02 · The layered design & module map

ADRA has three layers stacked so that the lowest one always carries the verdict.

Read order: 01 → **02** → 03. Landing: [architecture.md](./architecture.md).

## The three layers

| Layer | Modules | Property it guarantees |
|---|---|---|
| **1. Deterministic floor** | `adra/tools/*`, `critic.deterministic_attacks` | Tools are ground truth. A blocking finding raised here stands regardless of the model. Runs with no API key. |
| **2. Adversarial loop** | `orchestrator.py`, `skills/*`, `critic.py`, `filters.py`, `llm.py`, `rubric.py`, `rules_pack.py` | The model adds only what tools cannot settle; the critic is the single, blocking enforcement point and applies the finding filter. The judge (`judge.py`) is a comparison API outside the loop. |
| **3. Provenance** | `provenance.py`, `state.py` | Every run is an immutable, JSON-serializable record: the evidence + change-history layer. |

The ordering is the architecture: **layer 1 before layer 2**. The deterministic tools run
*first* (`ground`), and their findings are both (a) the grounding the model may not contradict
and (b) the evidence persisted in layer 3 (ADR-0001).

## The module map

![Module interrelations](../images/module_map.svg)

| Module | Responsibility |
|---|---|
| `adra/state.py` | The typed **domain model**: `Severity`, `Finding`, `ToolResult`, `CriticVerdict`, `RunState`. One contract end-to-end; everything is JSON-serializable. |
| `adra/rubric.py` | The shared adversarial **rubric**: each criterion is a frozen `RubricItem` (id, severity, category, `kind` ∈ deterministic/semantic, `applies_to`, `method`, `incident`). Consumed by both the deterministic critic and the critic prompt, so code and prompt cannot drift. |
| `adra/tools/*` | The deterministic tools (git merge-base, exact CI command, `bundle validate`, language/leak scan, test-discoverability, SQL probe). Each returns a `ToolResult`. |
| `adra/skills/*` | The `Skill` base + the six skills. Each owns `plan/ground/generate/revise/finalize`. |
| `adra/critic.py` | The blocking adversarial critic: deterministic red-team pass + LLM semantic pass, both rubric-driven. Produces a `CriticVerdict`. |
| `adra/judge.py` | A comparison API outside the loop: rubric-weighted scoring with **swap-and-average** + reference anchoring over two stored runs (`compare_runs`) or candidate drafts (`rank_drafts`). The loop never calls it. |
| `adra/rules_pack.py` | Rules packs (`adra-rules-pack` 1.0.0): safe loading, validation, the merged `RuleSet` with the origin of every item, and playbook validation. Packs are read once when `Settings` are built. |
| `adra/filters.py` | The finding filter: disabled items, pack filter rules and the intake's intended change, with every filtered finding kept and its origin recorded. |
| `adra/report.py` | The review report: the intended-change paragraph, the severity table (Severity, ID, Location, Finding, Impact, Evidence, Source) and the filtered findings. |
| `adra/catalog.py` | The model catalog: `adra/data/models.json` facts with their sources, role defaults, offline `list_models` and the optional live merge of the provider's model listing. |
| `adra/llm.py` | The tiny `ChatModel` seam: `mock` (offline, node-keyed canned answers) or a real provider via pydantic-ai. A `ModelRouter` resolves a model per role. |
| `adra/run.py` | The run API and the framework-free state machine (`RunHandle._loop`): threads `RunState` on the run's own worker thread, emits each event to the record and the sinks, writes the `RunRecord` summary; `RunStore` lists and re-opens runs. |
| `adra/events.py` | The `adra-run` contract: typed, frozen run events, record lines and the run summary (JSON Schema in `docs/contracts/`). |
| `adra/orchestrator.py` | The earlier entry point, `Orchestrator.run` returning `(RunState, RunRecord)`, built on the run handle. |
| `adra/provenance.py` | The record writer (`runs/<id>.jsonl`: each event appended and synced as it happens, then sealed with a SHA-256), `read_record`, and the `RunRecord` summary written to `runs/<id>.json`. |
| `adra/tools/commands.py` | The one command helper: argv lists only (no shell), a program allowlist, a timeout, process-tree kill on timeout or cancel. |
| `adra/connectors/*` | The connector `Protocol` family + adapters (GitHub, Azure DevOps, Databricks, Azure) + the offline emulator. |
| `adra/clients/*` | Client governance suites (the bundled fictional Northwind Data Platform); selected by `ADRA_CLIENT_DIR`. |
| `adra/nodes.py` | The fixed `Node` enum; every LLM call is tagged with the node it serves. |
| `adra/config.py` | Per-run `Settings` (provider, model, per-role routing, `max_rounds`, `allow_external_calls`, `client_dir`, secret keys, credential sources, command policy, limits), built once from an environment snapshot by `load_settings`; a run never reads `os.environ`. |
| `cli/__main__.py` | The `adra` command (`review` / `pr-eval` / `experiment` / `improve` / `document` / `decide` / `github-review` / `emu`). |

## How the pieces interrelate

- A **skill** owns five steps; only `ground` is deterministic. Skills differ only by **prompt +
  tools**; the orchestration is identical.
- The **critic** is skill-agnostic: it reads `RunState.grounding` (typed `ToolResult`s) + the
  `rubric` items applicable to the skill (`rubric.for_skill(skill)`), and produces a
  `CriticVerdict`. It is the **single enforcement point**.
- The **rubric** maps each criterion to a **client standard** (`ADR-xxxx` / `CASE-xxxx`) in the
  active client dir; `rubric.prompt_block(skill)` renders the applicable items into the critic
  prompt; the `kind == "deterministic"` items are enforced mechanically.
- The **judge** runs outside the loop: it compares the artifacts of finished runs
  (`compare_runs`) or ranks drafts (`rank_drafts`); it never decides a run (ADR-0005,
  amendment 2026-12-17).
- **Rules packs** extend the rubric, prompts, standards, language policy and filters as data;
  the merged `RuleSet` rides on the run's `Settings`, so `rubric.get` and `rubric.for_skill`
  answer with the pack overrides inside a run and the record lists the origin of every item.

## Extension points

![Extension points](../images/extension_points.svg)

| To add… | Do this |
|---|---|
| a **criterion** | semantic: an item in a rules pack `rubric/*.yaml`; deterministic: a `RubricItem` in `adra/rubric.py` with its check in `critic.py` or a tool (a pack may override its severity, never add one). |
| a **capability** | a playbook in a rules pack (`playbooks/*.yaml`), or a `Skill` subclass registered through the `adra.skills` entry-point group (`register_skill` at runtime); a name clash is refused. |
| a **tool** | a function returning a `ToolResult`; call it from a skill's `ground`, or list it in `adra/tools/registry.py` so playbooks can use it; accept a `fixture` so it replays offline. |
| a **provider** | configuration only (`ADRA_PROVIDER` / `ADRA_MODEL` / `ADRA_MODEL_<ROLE>`); the seam already speaks pydantic-ai. |
| a **platform** | a `Protocol`-conformant adapter in `adra/connectors/`. |

## See also

- [03_data-flow.md](./03_data-flow.md) · the contracts that cross each boundary above.
- [design notes (legacy)](../design.md) · the design-decisions table, kept as a pointer.
- [methodologies/03_shared-rubric.md](../methodologies/03_shared-rubric.md) · the rubric in depth.
