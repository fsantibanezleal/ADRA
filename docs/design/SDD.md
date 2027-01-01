# ADRA: method record (SDD)

This page is the record of ADRA's methods: the ladder of methods with the acceptance criterion
each one was declared with, the two proposed methods that go beyond the published ones, and
the research every notebook cites. It does not repeat the design. The design lives in
[design.md](../design.md), which points to the layered design
([architecture/02_layered-design.md](../architecture/02_layered-design.md)), the data flow
([architecture/03_data-flow.md](../architecture/03_data-flow.md)) and the decisions
([adr/README.md](../adr/README.md); the context methods are ADR-0010 to ADR-0016). The method
pages are [methodologies/06](../methodologies/06_scope-decision-table.md) to
[methodologies/10](../methodologies/10_plan-first-rule-gate.md), and the measured results
are [results/context/synthetic-1.1.0-r2.md](../results/context/synthetic-1.1.0-r2.md).

The tier names of this page (classical, sota, beyond, BS-n) and the ladder ids are internal
records. The notebooks, the README and the manuscripts name each method by what it does.

## Method ladder

The criteria are declared before any run on the product's data
(conventions/method-tiers-and-manuscripts.md section 1). The acceptance criterion column is
copied verbatim from the maintainer's design record of the context methods (2026-12-17, section 5); the gate column
names what enforces it.

| id | tier | method | acceptance criterion | gate |
|---|---|---|---|---|
| M-1 | classical | Scope decision table with pinned rules (collect hit policy over workspace, repository, task type, environment, action class) | Every pinned in-scope rule is always present; test over the synthetic corpus | `tests/context/test_context_scope.py`; the harness metric `pinned_presence` of `python -m adra context evaluate`; notebook `02-rule-selection/02-scope-decision-table` |
| M-2 | sota | Hybrid retrieval: BM25 plus dense embeddings fused by reciprocal rank fusion, contextual chunk headers, LLM listwise reranking (Contextual Retrieval plus RankGPT) | Baseline arm; recall at matched tokens reported on the synthetic corpus and on Capataz's labels | `tests/context/test_context_retrieval.py` and `tests/context/test_context_rerank.py`; the harness arms `hybrid` and `hybrid+scope`; notebook `02-rule-selection/03-hybrid-retrieval-compared` |
| M-3 | beyond | Scope-gated conformal rule selection with a fail-closed budget preflight (BS-1) | At alpha 0.1, held-out recall at least 0.9 minus the binomial 95 % half-width, and at least 10 points over the SOTA arm at matched mean tokens (paired bootstrap 95 % CI excluding 0) | `tests/context/test_context_conformal.py` and `tests/context/test_context_preflight.py`; the first criterion the harness evaluates; notebook `02-rule-selection/04-conformal-selection` |
| M-4 | beyond | Plan-first rule gate with order provenance (BS-2) | At least 30 % fewer violations per task than the best of a PolicyGuard-style verifier, AgentSpec-style runtime rules and ADRA's post-draft critic, with completion under policy at most 2 points lower and a false-block rate of at most 5 % | `tests/context/test_plan_gate.py`, `tests/context/test_plan_gate_conformance.py` and `tests/context/test_plan_gate_corpus.py`; the second criterion the harness evaluates; notebook `03-plan-gate/04-plan-gate-measured` |
| M-5 | classical | Post-draft critic: the review engine's critic reads the finished trajectory against the rules and blocks the calls it cites (review after the work, which the plan gate moves before the first call) | Comparison arm of BS-2 (`post_draft_critic`, model-backed); violations executed per task, completion under policy and the false-block rate reported on the 360 plan-gate scenarios | `tests/context/test_context_evaluate_v110.py` (the model-backed arms are listed and reported as not run without a model) and `tests/context/test_context_cli_v110.py`; the harness arm `post_draft_critic`; notebook `03-plan-gate/03-runtime-rules-and-verifiers-compared` |
| M-6 | sota | Runtime rules checked at each tool call in the AgentSpec style (trigger, predicate, enforcement; deterministic, no model) | Comparison arm of BS-2 (`agentspec_runtime`); the same three measures on the same scenarios | `tests/context/test_context_evaluate_v110.py` (its violations per task and its false-block rate on the scenarios); the harness arm `agentspec_runtime`; notebooks `03-plan-gate/03-runtime-rules-and-verifiers-compared` and `03-plan-gate/04-plan-gate-measured` |
| M-7 | sota | A model verifier per mutating call in the PolicyGuard style (the policy, the calls so far and the proposed call; allow, or block citing rule ids) | Comparison arm of BS-2 (`policyguard_verifier`, model-backed); the same three measures on the same scenarios | `tests/context/test_context_evaluate_v110.py` and `tests/context/test_context_cli_v110.py` (reported as not run without a model); the harness arm `policyguard_verifier`; notebook `03-plan-gate/03-runtime-rules-and-verifiers-compared` |

The last three rows were added on 2026-12-21, copied from the design record: they are the
comparators named in BS-2's criterion, made ladder rows so each is taught and measured by its
own name (a level 3 notebook of the plan gate); as comparison arms they carry no acceptance
threshold of their own, so adding them after the 0.8.0 results changes no criterion. The two
model-backed arms are measured only with a configured model; the offline `mock` provider is
never a measurement of them.

In the harness the comparison arm of BS-1 is named by its method, the hybrid retrieval arm
(`adra/context/evaluate.py`, `CRITERIA`); the criterion text is otherwise the one above.

## Beyond the state of the art

### BS-1: scope-gated conformal rule selection with a fail-closed budget preflight

- **Hypothesis.** A selection that keeps every pinned rule that holds, then admits every
  candidate of the scope-gated pool whose fused retrieval score clears a threshold calibrated
  by conformal risk control, reaches a declared recall floor on held-out tasks, where a
  fixed-depth hybrid ranking at the same mean token cost does not; and a budget preflight that
  splits, compresses or escalates instead of truncating keeps that floor honest when the set
  does not fit.
- **Method.** The mandatory set of the scope decision table, plus the candidates with a
  score at or above the largest threshold whose corrected risk
  `n / (n + 1) R_n(t) + B / (n + 1)` is at most alpha (loss: the missed fraction of the
  applicable rules, B = 1); then the preflight in the order fits, split required, compressed,
  escalate (`adra/context/conformal.py`, `adra/context/preflight.py`; ADR-0013, ADR-0014;
  [methodologies/09](../methodologies/09_conformal-rule-selection.md)).
- **Evaluation.** The grouped temporal split of the synthetic corpus at 2025-12-01 (370
  calibration tasks, 270 test tasks, 28 cold-start tasks); held-out recall at alpha 0.1
  against 0.9 minus the binomial 95 % half-width; the paired difference with the hybrid
  retrieval arm at matched mean tokens with a paired percentile bootstrap (2000 resamples,
  seed 17).
- **Source.** The maintainer's persisted method research (2026-12-17), candidate C1; conformal risk control
  (Angelopoulos et al., https://arxiv.org/abs/2208.02814).
- **Result on the synthetic corpus 1.1.0.** Met: held-out recall 0.886 against the floor
  0.864, and 0.524 over the hybrid retrieval arm at matched mean tokens, interval
  [0.503, 0.544] ([results](../results/context/synthetic-1.1.0-r2.md)). On Capataz's labels: not
  yet measured.

### BS-2: plan-first rule gate with order provenance

- **Hypothesis.** Checking a typed plan before the first tool call (compiled rule predicates,
  sequence rules included, and the provenance of every mutating step in the owner's messages
  or a recorded standing order), then holding each call to the approved plan, executes fewer
  rule violations per task than checking each call on its own or criticising the finished
  draft, without refusing much compliant work.
- **Method.** `gate` over the plan (empty plan, order provenance, compiled `forbid`,
  `require_before` and `require_after` checks, a model verifier for the rest), `approve`, then
  `check_call` per call with re-planning on a deny (`adra/context/plan_gate/`; ADR-0015,
  ADR-0016; [methodologies/10](../methodologies/10_plan-first-rule-gate.md)).
- **Evaluation.** The 360 scripted scenarios of `plan_gate.jsonl`; violations executed per
  task, completion under policy and the false-block rate, paired across arms with a
  percentile bootstrap over scenarios.
- **Source.** The persisted method research, candidate C3; AgentSpec
  (https://arxiv.org/abs/2503.18666) and PolicyGuard (https://arxiv.org/abs/2606.29225) for
  the comparators; completion under policy from ST-WebAgentBench
  (https://arxiv.org/abs/2410.06703).
- **Result on the synthetic scenarios.** Not met. Against the AgentSpec-style runtime rules
  (the only comparator that runs without a model) the gate executes 85.6 % fewer violations
  per task, interval [78.8 %, 91.5 %], and completes 21.4 points more scenarios under policy,
  but its false-block rate is 0.099, interval [0.084, 0.116] (125 refused compliant calls of
  1258), against the declared 0.05. The two model-backed comparators were not run offline
  ([results](../results/context/synthetic-1.1.0-r2.md)). The earlier run
  (`synthetic-1.1.0`, the one the manuscripts cite) counted 0.107: it also counted nine
  refusals of violating calls the agent had repaired (issue 60).

## Research basis

Every source a notebook cites is listed here with its DOI or link. The context methods rest on
the maintainer's persisted method research of 2026-12-17, whose sources are the rows below; the
review engine's lineage is [methodologies/01](../methodologies/01_adversarial-spine.md).

| decision | what the research found | source |
|---|---|---|
| A review run critiques its own draft before it is accepted | Interleaving reasoning with tool actions and observations grounds a model's output | Yao et al., ReAct, https://arxiv.org/abs/2210.03629 |
| The critic is a separate, blocking pass | Verbal feedback from an evaluator improves later attempts | Shinn et al., Reflexion, https://arxiv.org/abs/2303.11366 |
| The revise loop is bounded | Iterative self-feedback refines outputs, with diminishing returns | Madaan et al., Self-Refine, https://arxiv.org/abs/2303.17651 |
| The critic reads a written rubric | Critique and revision against an explicit list of principles | Bai et al., Constitutional AI, https://arxiv.org/abs/2212.08073 |
| Tool results ground the critic's first pass | A model critiques its own output with the help of external tools | CRITIC, https://arxiv.org/abs/2305.11738 |
| Rules are selected, not all loaded | Performance is U-shaped over the position of the relevant passage in a long context | Lost in the Middle, https://doi.org/10.1162/tacl_a_00638 |
| Rules are selected, not all loaded | Performance degrades as input length grows, even on simple tasks | Chroma, Context Rot, https://research.trychroma.com/context-rot |
| Rules are selected, not all loaded | Instruction following falls as the number of simultaneous instructions grows (the best models reach 68 % at 500 instructions) | Jaroslawicz et al., IFScale, https://arxiv.org/abs/2507.11538 |
| Static instruction files are the common practice | Agent memory files are loaded whole at session start | Claude Code memory documentation, https://code.claude.com/docs/en/memory |
| The scope table uses a decision-table hit policy | DMN decision tables with the collect hit policy return every matching row | OMG, Decision Model and Notation 1.5, https://www.omg.org/spec/DMN/1.5 |
| The scope table uses a decision-table hit policy | The hit policies of DMN decision tables as an engine implements them | Camunda, DMN hit policy, https://docs.camunda.io/docs/components/modeler/dmn/decision-table-hit-policy/ |
| Scope matching is a pattern match over facts | Efficient many-pattern, many-object matching for production systems | Forgy, Rete, https://doi.org/10.1016/0004-3702(82)90020-0 |
| Scope matching is policy evaluation over a request | Declarative policies evaluated over structured input | Open Policy Agent documentation, https://www.openpolicyagent.org/docs |
| Rules scoped by path patterns | Settings scoped to files by glob sections | EditorConfig, https://editorconfig.org/ |
| Lexical retrieval uses BM25 | The probabilistic relevance framework behind BM25 | Robertson and Zaragoza, https://doi.org/10.1561/1500000019 |
| The BM25 variant is Lucene's | The Lucene variant of BM25 | Kamphuis, de Vries, Boytsov and Lin, ECIR 2020, https://doi.org/10.1007/978-3-030-45442-5_4 |
| BM25 runs through `bm25s` | A fast BM25 implementation with sparse matrices | Lu, BM25S, https://arxiv.org/abs/2407.03618 |
| Dense retrieval complements BM25 | Dual-encoder dense retrieval trained on question and passage pairs | Karpukhin et al., DPR, https://arxiv.org/abs/2004.04906 |
| Rankings are fused by reciprocal rank fusion | Reciprocal rank fusion with k = 60 outperforms Condorcet and individual rank learning methods | Cormack, Clarke and Buttcher, SIGIR 2009, https://doi.org/10.1145/1571941.1572114 |
| Units carry a contextual header | A chunk-specific context prepended before indexing cut failed top-20 retrievals from 5.7 % to 2.9 % | Anthropic, Contextual Retrieval, https://www.anthropic.com/engineering/contextual-retrieval |
| Listwise reranking with a chat model | A chat model reranks passages listwise in sliding windows | Sun et al., RankGPT, EMNLP 2023, https://doi.org/10.18653/v1/2023.emnlp-main.923 and https://github.com/sunnweiwei/RankGPT |
| Retrieval for tool and rule selection | Retrieving the tool descriptions a request needs cut prompt tokens by over 50 % | Gan and Sun, RAG-MCP, https://arxiv.org/abs/2505.03275 |
| Recall is compared at matched tokens, with outcome metrics | The exact governing rule reached rank 1 for only 7 % of states, yet retrieved assertions worked about as well as the gold rule | Ding and De la Cruz Weinstein, When Retrieval Metrics Mislead, https://arxiv.org/abs/2606.23937 |
| The selection threshold comes from conformal risk control | Conformal risk control bounds the expected value of a monotone loss | Angelopoulos et al., Conformal Risk Control, https://arxiv.org/abs/2208.02814 |
| Conformal methods in practice | A gentle introduction to conformal prediction and risk control | Angelopoulos and Bates, https://arxiv.org/abs/2107.07511 |
| Weighted calibration under shift | Weighted conformal prediction under covariate shift | Tibshirani et al., https://arxiv.org/abs/1904.06019 |
| Weighted calibration without exchangeability | Coverage with fixed weights, with a loss term for the shift | Barber et al., Conformal prediction beyond exchangeability, https://arxiv.org/abs/2202.13415 |
| Risk control for other selection rules | Risk control by multiple testing over thresholds | Learn then Test, https://arxiv.org/abs/2110.01052 |
| Conformal guarantees for retrieval | Coverage-controlled filtering of retrieved snippets meets a target coverage with 2 to 3 times less retained context | Chakraborty et al., https://arxiv.org/abs/2511.17908 |
| Paired bootstrap intervals | The percentile bootstrap | Efron and Tibshirani, An Introduction to the Bootstrap, https://doi.org/10.1201/9780429246593 |
| Paired bootstrap for retrieval comparisons | Bootstrap tests for information retrieval evaluation | Sakai, SIGIR 2006, https://doi.org/10.1145/1148170.1148261 |
| Runtime rules checked per action | Trigger, predicate and enforcement rules over agent actions | Wang, Poskitt and Sun, AgentSpec, https://arxiv.org/abs/2503.18666 |
| Policy-guided shielding of agents | Verifiable rules extracted from policy documents into probabilistic rule circuits | Chen, Kang and Li, ShieldAgent, https://arxiv.org/abs/2503.22738 |
| A model verifier per action | A model reads the policy and the trajectory and allows or blocks each proposed action | Kang, Yu and Hwang, PolicyGuard, https://arxiv.org/abs/2606.29225 |
| Order provenance and a fail-closed preflight | Trusted policies must stay present, intact and scoped before an action; typed provenance and a preflight that fails closed | Santos-Grueiro, Ghost in the Context, https://arxiv.org/abs/2605.12535 |
| Completion under policy | Completion that counts only the tasks finished without a policy violation (24.3 % falls to 15.0 %) | ST-WebAgentBench, https://arxiv.org/abs/2410.06703 |
| Failures are structural | 14 failure modes in 3 categories from over 1,600 annotated traces | Cemri et al., MAST, https://arxiv.org/abs/2503.13657 |
| Presence is not adherence | Coding agents followed 38.4 to 52.5 % of the process requirements in their instructions | Ling et al., https://arxiv.org/abs/2612.12229 |
