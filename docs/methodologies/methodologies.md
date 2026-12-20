# Methodologies

The methods that make ADRA's verdicts defensible rather than opinionated. Five spines, each
grounded in the engine code **and** in validated literature (real DOIs/arXiv ids from
[`../../refs/references.bib`](../../refs/references.bib)).

## Read in order

1. [01_adversarial-spine.md](./01_adversarial-spine.md): the generate → critic → revise loop:
   refute, don't bless; the research lineage (ReAct, Reflexion, Self-Refine, Constitutional AI,
   multi-agent debate) and why the critic is blocking.
2. [02_llm-as-judge.md](./02_llm-as-judge.md): LLM-as-a-judge with documented bias mitigations:
   swap-and-average, reference anchoring, rubric weighting, with the scoring equation.
3. [03_shared-rubric.md](./03_shared-rubric.md): one typed rubric as the single source of the
   criteria; deterministic vs semantic items; the "code and prompt can't drift" property.
4. [04_deterministic-first.md](./04_deterministic-first.md): grounding-first ("don't infer,
   diagnose"): tools settle what they can, the model adds the rest, the floor carries the verdict.
5. [05_human-escalation.md](./05_human-escalation.md): disciplined escalation: never silent
   approval; what stays human-owned and why (NIST AI RMF *manage/govern*).

Context assembly for rule selection (`adra/context`):

6. [06_scope-decision-table.md](./06_scope-decision-table.md): the scope decision table with
   pinned rules: collect hit policy, the mandatory set, the fail-closed budget.
7. [07_hybrid-retrieval.md](./07_hybrid-retrieval.md): hybrid retrieval with reciprocal rank
   fusion, contextual headers and listwise reranking, with the BM25 and RRF equations.
8. [08_context-evaluation-protocol.md](./08_context-evaluation-protocol.md): the evaluation
   protocol: grouped temporal split, metrics, paired bootstrap, the results format.
9. [09_conformal-rule-selection.md](./09_conformal-rule-selection.md): scope-gated conformal
   rule selection: a threshold calibrated by conformal risk control on past tasks, and the
   fail-closed budget preflight (fits, split, compress, escalate).
10. [10_plan-first-rule-gate.md](./10_plan-first-rule-gate.md): the plan-first rule gate with
    order provenance: a typed plan checked before the first tool call, compiled predicates,
    a cited verifier, and execution conformance on every call.

## The spine at a glance

| Method | Core claim | Engine locus | Key references |
|---|---|---|---|
| Adversarial validation | The critic's job is to **refute** each artifact, not bless it; bounded revise then escalate. | `orchestrator.py`, `critic.py` | Reflexion · Self-Refine · Constitutional AI · multi-agent debate · *Spontaneous Reward Hacking* |
| LLM-as-judge + bias | Scoring with **swap-and-average + reference anchoring + rubric weights** counters position/verbosity/self-preference bias. | `judge.py`, `prompts/judge.md` | MT-Bench (Zheng 2023) · position-bias-in-rubric-judges |
| Shared rubric | The adversarial criteria are **data**, consumed by both the deterministic checks and the critic prompt. | `rubric.py` | Constitutional AI (critique against written principles) |
| Deterministic-first | Tools run first, are ground truth, carry the verdict; the model adds only what tools can't settle. | `tools/*`, `critic.deterministic_attacks` | *Why LMs Hallucinate* · *Calibrated LMs Must Hallucinate* · *Spontaneous Reward Hacking* |
| Human escalation | High-consequence calls stay human-owned; escalation is correct behavior, not failure. | `orchestrator.run`, `decide` skill | NIST AI RMF (GenAI Profile) · ToolEmu · Rudin 2019 (decision support) |
| Scope decision table | Pinned rules whose scope holds are always selected; if they exceed the budget the selection fails closed. | `context/scope.py`, `context/selection.py` | OMG DMN (collect hit policy) |
| Hybrid retrieval | BM25 and dense rankings fused by RRF over contextually headed units, reranked listwise. | `context/retrieval.py`, `context/rerank.py` | Robertson and Zaragoza 2009 · Cormack et al. 2009 · Contextual Retrieval 2024 · RankGPT 2023 |
| Context evaluation | Temporal split grouped by incident, recall at matched tokens, paired bootstrap intervals. | `context/evaluate.py` | Efron and Tibshirani 1994 · Sakai 2006 |
| Conformal rule selection | A calibrated threshold controls the expected missed fraction of applicable rules; a set that does not fit is split, compressed or escalated, never truncated. | `context/conformal.py`, `context/preflight.py` | Conformal Risk Control (ICLR 2024) · Tibshirani et al. 2019 · Barber et al. 2022 |
| Plan-first rule gate | Every mutating step needs an approved plan step and the owner's order; each call is matched to a step and re-checked. | `context/plan_gate/` | AgentSpec (ICSE 2026) · PolicyGuard · ST-WebAgentBench |

## What this section IS and is NOT

- **IS** the methodological backbone tied to specific engine code and real sources.
- **IS NOT** a research survey for its own sake: every method here is *implemented*. Where a paper
  is cited, it explains a choice that exists in `adra/`, not an aspiration.

## See also

- [../architecture/architecture.md](../architecture/architecture.md): how these methods are wired.
- [../../refs/README.md](../../refs/README.md): the annotated bibliography (grouped by pillar).
- [../use-cases/use-cases.md](../use-cases/use-cases.md): the methods applied per skill.
