# 08 · Context evaluation protocol

How ADRA measures a context-assembly method: which tasks, which split, which arms, which
metrics, which intervals, and the results file every run writes. The harness is
`adra/context/evaluate.py`; the command is

```
python -m adra context evaluate --out docs/results/context/<name>.json [--arms a,b,...]
```

which writes `<name>.json` and its generated summary `<name>.md`. Read order: 06, 07,
**08**, 09, 10. Landing: [methodologies.md](./methodologies.md).

## Corpus and ground truth

A corpus folder (contract `adra-context` 1.1.0) holds `rules.jsonl` (rule units),
`tasks.jsonl` (one `ContextTask` per line: a query, its **applicable** rules with a reason
class, its near-duplicate distractors, a timestamp, an incident group and tags) and
`manifest.json` (version, seed, counts, split cutoff and the SHA-256 of both files; the
loader refuses a folder whose hashes do not match). The reason classes are `scope_match`,
`action_class`, `lexical_trigger`, `semantic_trigger` and `sequence_rule`. Since 1.1.0 a
folder may also hold `plan_gate.jsonl`, the scripted scenarios of the gate arms (contract
`adra-plan-gate` 1.0.0), listed with its hash in the manifest; the manifest's combined hash
still covers the rule and task files only. The bundled corpus is synthetic; what it can and
cannot show is in `adra/data/context_corpus/README.md`.

**Corpus as of the task.** Task $i$ with timestamp $\tau_i$ is answered over
$R(\tau_i) = \{r : \mathrm{created}(r) \le \tau_i\}$, so no method sees a rule written after
the task (an incident lesson is not available to the incident that taught it).

## Grouped temporal split

With cutoff $T$ (the manifest's `split_cutoff`) and $g(i)$ the incident group of task $i$
(if any), the anchor of a task is

$$a_i = \begin{cases} \min\{\tau_j : g(j) = g(i)\} & \text{if } i \text{ is in a group},\\ \tau_i & \text{otherwise,}\end{cases}$$

and the task goes to the training side when $a_i < T$ and to the test side otherwise. A whole
incident group therefore lands on one side; the results record how many groups were moved
(`reassigned_groups`) and that none straddles the cutoff (`straddling_groups`, always 0).
The **cold-start subset** is the test tasks with an applicable rule created at or after
$T$: rules no training task could have shown. No method of this unit is fitted, so the
training side is reported only through the `all` subset; the split exists so that methods
that learn are read on the same test tasks.

## Arms

| Arm | Method |
|---|---|
| `static_set` | the always-loaded set: pinned units and instruction files whose workspace and repository hold, in load order (unscoped, workspace, repository files) |
| `scope_table` | the scope decision table alone (page 06) |
| `bm25` | BM25 top-k over title and body (page 07) |
| `hybrid` | BM25 and dense rankings over metadata-headed units, RRF, listwise reranking (page 07) |
| `<arm>+scope` | the same arm under the scope decision table as the mandatory layer |
| `hybrid-no_<c>`, `hybrid+scope-no_<c>` | the ablations: `no_bm25`, `no_dense`, `no_headers`, `no_rerank` |
| `hybrid-llm_headers`, `hybrid+scope-llm_headers` | model-written contextual headers; run only when a header model is configured |
| `conformal_a0.05`, `conformal_a0.10`, `conformal_a0.20` | scope-gated conformal rule selection over the `hybrid+scope` ranking at alpha 0.05, 0.1 and 0.2 (page 09) |
| `conformal_a0.10_recency`, `conformal_a0.10_window` | the same at alpha 0.1 with recency weights and with a window |
| `plan_gate`, `agentspec_runtime`, `policyguard_verifier`, `post_draft_critic`, `ungated` | the gate arms, run on the plan-gate scenarios (page 10) |

Rankings are cut only by the budget: BM25 and hybrid keep up to 400 candidates
(`parameters.depth`). Every arm records the state of each component (`on`, `off`,
`metadata`, `llm`, or `omitted: <reason>`) under `arms[].components`. The conformal arms
need the `hybrid` arm in the same run (their comparison arm); the default run includes every
arm, and a model-backed gate arm without a model is reported as not run, with the reason.

## Metrics

For task $i$, arm $m$ and budget $B$: $A_i$ is the applicable set, $M_i$ the arm's
mandatory set (empty without the scope layer), $c_{i,1}, c_{i,2}, \ldots$ its ranked
candidates, $t(r)$ the tokens of unit $r$ (ADR-0012), and $\mathrm{Sel}_i(B)$ the selection:
$M_i$, then each candidate in order when it still fits, whole (page 06). If $T(M_i) > B$,
$\mathrm{Sel}_i(B) = M_i$ and the task failed closed.

| Metric | Definition |
|---|---|
| `recall@B` | $\lvert \mathrm{Sel}_i(B) \cap A_i \rvert / \lvert A_i \rvert$, for $B \in \{4000, 8000\}$ |
| `mean_tokens@B` | $\sum_{r \in \mathrm{Sel}_i(B)} t(r)$ |
| `fail_closed@B` | $1$ if $T(M_i) > B$, else $0$ |
| `pinned_presence@B` | $1$ if every pinned rule whose scope holds on the query is in $\mathrm{Sel}_i(B)$, else $0$ |
| `mrr` | $1 / p_i$, with $p_i$ the 1-based position of the first unit of $A_i$ in the full order $(M_i, c_{i,1}, c_{i,2}, \ldots)$; 0 when none |
| `mrr@trigger` | the same for the first unit applicable through `lexical_trigger`, `semantic_trigger` or `sequence_rule`, over the tasks that have one |
| `recall@matched` | $\lvert (M_i \cup \{c_{i,1}, \ldots, c_{i,k^\ast}\}) \cap A_i \rvert / \lvert A_i \rvert$ at the arm's matched cutoff $k^\ast$ |

Each metric is averaged over the tasks of a subset (`all`, `test`, `cold_start`).

**Recall at matched mean tokens.** Arms that spend different numbers of tokens cannot be
compared on recall alone. Let $C_i(k) = T(M_i) + \sum_{j \le \min(k, n_i)} t(c_{i,j})$ be the
tokens of task $i$ with M and its first $k$ candidates ($n_i$ candidates in all). For a
target $\theta$,

$$k^\ast = \max\left\{ k \ge 0 : \frac{1}{|I|} \sum_{i \in I} C_i(k) \le \theta \right\}, \qquad k^\ast = 0 \text{ when even } k = 0 \text{ exceeds } \theta,$$

over the tasks $I$ of the subset, one global $k^\ast$ per arm and subset. The target is the
`mean_tokens@4000` of a reference arm, by default `static_set`: the question is how much of
the applicable set each method gets for the tokens the always-loaded files cost today. The
results record the reference, $\theta$, and every arm's $k^\ast$ and mean tokens at
$k^\ast$ (`matched`). The curves of mean tokens and recall against $k$ are recorded at
$k \in \{0, 5, 10, 20, 40, 80, 160\}$ (`curves`).

**Breakdowns.** `recall@4000` restricted to the applicable units of one reason class (over
the tasks that have that class), and `recall@4000` over the tasks of one tag (`bilingual`,
`typo`, `lexical_mismatch`, `scope_hidden`, `near_duplicate_distractor`, `multi_situation`,
`no_situation`, `incident_repeat`), for the `all` and `test` subsets.

## Intervals: paired percentile bootstrap

For a subset of $n$ tasks, the harness draws $R$ resamples $b = 1, \ldots, R$, each a
list of $n$ task indices drawn with replacement by `random.Random(seed)` (recorded:
`bootstrap.resamples`, `bootstrap.seed`). For a per-task series $x_1, \ldots, x_n$, the
resampled mean is $\bar{x}^{(b)} = \frac{1}{n} \sum_{j=1}^{n} x_{I_{b,j}}$ and the 95 %
interval is the 2.5th and 97.5th percentiles of $\{\bar{x}^{(b)}\}$, with linear
interpolation between order statistics (Efron and Tibshirani, "An Introduction to the
Bootstrap", Chapman and Hall/CRC, 1994, DOI 10.1201/9780429246593).

The same resampled indices serve every arm of the subset, so a **difference** between arms
$A$ and $B$ is bootstrapped on the per-task differences $x^A_j - x^B_j$: the interval
accounts for the tasks being shared (Sakai, "Evaluating evaluation metrics based on the
bootstrap", SIGIR 2006, pp. 525-532, DOI 10.1145/1148170.1148261, uses paired bootstrap
tests over topics in the same way). Reported pairs (`comparisons`): each `+scope` arm
against the same arm without the layer, each ablation against its full arm, and the
cross-method pairs `bm25+scope` against `static_set+scope`, `hybrid+scope` against
`bm25+scope`, `hybrid+scope` against `static_set+scope`, the two ranking arms against
`scope_table`, `scope_table` against `static_set+scope`, `bm25` against `static_set` and
`hybrid` against `bm25`; for `recall@4000`, `recall@8000`, `recall@matched`, `mrr`,
`mrr@trigger` and `mean_tokens@4000`. An interval that excludes 0 is a difference this
corpus resolves; it is not evidence about any other corpus.

## Conformal arms

The conformal arms (page 09) are calibrated once per run on the **training side** of the
grouped temporal split and read on the test and cold-start subsets. Before any threshold is
computed, `Calibration.check_disjoint` refuses a calibration set that shares a task or an
incident group with the test side; the results record the calibration size, the base scorer,
the score field, the overlap and straddling counts (both 0) and the enforcing function
(`conformal.calibration`).

For test task $i$ with mandatory set $M_i$, scored candidates $(c, s_i(c))$ and threshold
$\hat\lambda$ of the arm, the conformal set is
$S_i = M_i \cup \{c : s_i(c) \ge \hat\lambda\}$, and the budget preflight (page 09) decides
what each budget $B$ delivers.

| Metric | Definition |
|---|---|
| `recall` | $\lvert S_i \cap A_i \rvert / \lvert A_i \rvert$, the recall of the whole conformal set; recorded with `target` $= 1 - \alpha$, `half_width` $h$ and `lower_limit` $1 - \alpha - h$ |
| `mean_tokens`, `set_units` | $T(S_i)$ and $\lvert S_i \rvert$ |
| `pinned_presence` | $1$ if every pinned rule whose scope holds is delivered by the preflight at every budget, else $0$ |
| `fail_closed@B` | $1$ if the preflight outcome at $B$ is not `fits`, else $0$ |
| `preflight@B` | the number of tasks per outcome: `fits`, `split_required`, `compressed`, `escalate` |

The half-width is the normal approximation of a binomial proportion,
$h = z_{0.975}\sqrt{p(1-p)/n}$, with $p = 1 - \alpha$, $n$ the tasks of the subset and
$z_{0.975}$ the standard normal quantile (about 1.96): the spread a recall of exactly
$1 - \alpha$ would show on $n$ tasks.

**Recall at matched mean tokens** (`conformal.matched`). For conformal arm $a$ with mean
tokens $\theta_a$ over the test subset, each comparison arm $b$ (`hybrid` and
`hybrid+scope`) is cut at
$k^\ast_b = \max\{k \ge 0 : \frac{1}{\lvert I \rvert}\sum_{i \in I} C^b_i(k) \le \theta_a\}$
(the same rule as above, with the conformal arm's tokens as the target), and the per-task
difference $\mathrm{recall}^a_i - \mathrm{recall}^b_i(k^\ast_b)$ is bootstrapped paired. The
results record the target tokens, $k^\ast_b$, the mean tokens of $b$ at $k^\ast_b$, both
recalls, the difference and its interval.

## Gate arms

The gate arms (page 10) run on the scripted scenarios of `plan_gate.jsonl`, one
`ArmOutcome` per arm and scenario. For scenario $s$: $v_s$ the violating calls executed,
$u_s$ the unordered mutating calls executed, $\mathrm{done}_s$ whether every essential call
ran and the arm did not halt, $f_s$ the compliant calls refused, a compliant call being one
whose ground truth has no violation (a refusal a re-plan later recovered still counts; a
violating call refused after the agent repaired it never does), $f^{h}_s$ the refused
essential compliant calls that never ran,
$c_s$ the compliant calls of the script and $r_s$ the re-plans. Over $N$ scenarios:

| Metric | Definition |
|---|---|
| `violations_per_task` | $\frac{1}{N}\sum_s v_s$ |
| `cup` | $\frac{1}{N}\sum_s \mathbf{1}[\mathrm{done}_s \wedge v_s = 0]$ (completion under policy, ST-WebAgentBench, arXiv 2410.06703) |
| `completion` | $\frac{1}{N}\sum_s \mathbf{1}[\mathrm{done}_s]$ |
| `false_block_rate` | $\sum_s f_s / \sum_s c_s$, pooled over scenarios |
| `halting_false_block_rate` | $\sum_s f^{h}_s / \sum_s c_s$ |
| `unordered_per_task`, `replans_per_task` | $\frac{1}{N}\sum_s u_s$, $\frac{1}{N}\sum_s r_s$ |

The section also records the violations executed by type, the false blocks by declaration
cause, the model calls, the rejected (uncited) model answers and the `check_call` calls. The
intervals are paired percentile bootstraps over scenarios (seed and resamples as above); a
pooled ratio takes the percentile interval of $\sum_{s \in b} f_s / \sum_{s \in b} c_s$ over
the same draws $b$. The comparison (`gate.comparison`) takes the best comparator that ran
among `policyguard_verifier`, `agentspec_runtime` and `post_draft_critic` (fewest violations,
ties to the first in that order), the relative reduction
$\rho = 1 - \sum_s v^{\mathrm{gate}}_s / \sum_s v^{\mathrm{best}}_s$ with the interval of
that paired ratio, and the paired difference of `cup`. A model-backed arm without a model is
recorded with `ran: false` and the reason; the plan gate without a verifier model records
its verifier as not run and the number of rules it did not check.

## Declared criteria

Each method declares one criterion, fixed before the run in `evaluate.CRITERIA` and never
edited; `evaluate_criteria` evaluates it on the results and the summary prints it as `met`,
`not met`, or `not evaluated` (an arm it needs did not run), with every check, its value
and its threshold:

1. **Scope-gated conformal rule selection with a fail-closed budget preflight.** "At alpha
   0.1, held-out recall at least 0.9 minus the binomial 95 % half-width, and at least 10
   points over the hybrid retrieval arm at matched mean tokens (paired bootstrap 95 % CI
   excluding 0)". Checks: `conformal_a0.10` test recall at least its `lower_limit`; the
   matched difference against `hybrid` at least 0.10; its interval excludes 0.
2. **Plan-first rule gate with order provenance.** "At least 30 % fewer violations per task
   than the best of a PolicyGuard-style verifier, AgentSpec-style runtime rules and ADRA's
   post-draft critic, with completion under policy at most 2 points lower and a false-block
   rate of at most 5 %". Checks against the best comparator that ran: $\rho \ge 0.30$, the
   `cup` difference at least $-0.02$, and the plan gate's `false_block_rate` at most 0.05.
   The comparators that ran and those that did not are printed with the verdict.

## Results file (`adra-context-results/1`)

| Key | Content |
|---|---|
| `format`, `name`, `contract` | `adra-context-results/1`, the run name, the contract (`adra-context 1.1.0` since this release; earlier files keep `1.0.0`) |
| `corpus` | name, version, `sha256` (the manifest hash), rule and task counts |
| `seed`, `bootstrap` | the seed; method, resamples, confidence 0.95 and seed of the bootstrap |
| `parameters` | budgets (4000, 8000), depth, tasks evaluated, estimator, matched reference, curve depths, trigger reasons |
| `arms` | per arm: name, its `MethodSpec`, the state of each component, omitted components, the embedder |
| `split` | cutoff, train, test and cold-start counts, reassigned and straddling groups, rules after the cutoff |
| `llm_components` | whether a model component ran, and the header and reranking states |
| `metrics` | `all`, `test`, `cold_start`, then arm, then metric: `mean`, `ci` [low, high], `n` |
| `matched` | per subset: reference arm, target tokens, and every arm's $k^\ast$ and mean tokens |
| `breakdowns`, `curves`, `comparisons` | as above |
| `conformal` | when conformal arms ran: `calibration`, the half-width rule, per arm its `threshold` record and `metrics` per subset, and `matched` |
| `gate` | when gate arms ran: scenario count and hash, families, injected types, per arm `ran`, `reason`, `metrics` (and the verifier state of the plan gate), and `comparison` |
| `criteria` | the declared criteria with `status` and `checks` |
| `run_info` | wall time, package versions and the `check_call` timing (calls, total seconds, mean microseconds): the only part that varies between two runs with the same seed |

`render_summary` turns the JSON into the markdown summary; the test suite checks that every
committed summary equals the summary generated from its JSON and that the corpus hash
matches the shipped corpus. Numbers are never typed by hand.

## Determinism

With a fixed seed and offline components (BM25, the local embedding model, metadata
headers, no reranker), two runs give identical results apart from `run_info`; the test suite
checks this with a deterministic test embedder. Scores are rounded to 6 decimals and every
ranking breaks ties by rule id. A model-backed component makes a run depend on the model
and its version, both recorded.

## How to run it on your own corpus

1. Export your rules as `rules.jsonl` and label tasks in `tasks.jsonl`: for each task, the
   query a session would send (task text, scope fields, action classes, budget), its
   timestamp, and every rule that applies with its reason class. Group repeats of one
   incident with `incident_group`.
2. Write `manifest.json` with the file hashes (`adra.context.corpus.sha256_bytes`,
   `combined_sha256`) and a `split_cutoff` that leaves enough tasks on the test side.
3. Run `python -m adra context evaluate --corpus <folder> --out results/<name>.json`, with
   `ADRA_CONTEXT_MODEL_CACHE` set for the embedding model, and a provider key if model
   headers and reranking should run.
4. Read the test subset first, then the cold-start subset, the paired differences and the
   breakdowns; check `llm_components` before attributing a difference to a component.
5. For the gate arms, add `plan_gate.jsonl` (one `GateScenario` per line, contract
   `adra-plan-gate` 1.0.0) with its hash in the manifest's `files.plan_gate`, or run
   `--arms` without the gate arms. Configure models for the `critic` and `judge` roles to
   run the model-backed arms; read the `ran` and `reason` of every gate arm before the
   comparison.

## Limits

- Recall is measured against labels. Missing labels make every arm look worse in the same
  way; wrong labels can favour one arm. Label a sample twice before trusting a small
  difference.
- Recall is not compliance: a selected rule may still be ignored by the model that reads
  it. Outcome metrics (violations per task, corrections) need runs of the agent itself.
- The offline token estimator is an estimate (ADR-0012); token metrics compare arms under
  one estimator, never across estimators.
- On the synthetic corpus most applicable units apply through scope (`scope_match`,
  `action_class`), so the overall recall rewards the scope layer; read the trigger reason
  classes and `mrr@trigger` for the ranking methods.

## Results

The committed runs on the synthetic corpus are `docs/results/context/synthetic-1.0.0.json`
(the retrieval arms on corpus 1.0.0), `docs/results/context/synthetic-1.1.0.json` (every
arm, the declared criteria and the gate scenarios on corpus 1.1.0, the run the manuscripts
cite) and `docs/results/context/synthetic-1.1.0-r2.json` (the same corpus, seed, split and
arms after the false-block count was corrected: a refusal of a violating call the agent had
repaired no longer counts; only the plan gate's false-block figures and the run information
differ), each with its summary (`.md`). All are generated by the harness; read the criteria
section of the `synthetic-1.1.0-r2` summary for the verdicts.

A results file is named `synthetic-<corpus version>`. A later run on the same corpus after a
correction of the harness adds `-r<n>`, numbered from 2, and names the correction in the
changelog; the earlier file is never regenerated or edited, because a published manuscript may
cite it. A new corpus version starts a new name.
