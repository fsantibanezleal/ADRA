# 08 · Context evaluation protocol

How ADRA measures a context-assembly method: which tasks, which split, which arms, which
metrics, which intervals, and the results file every run writes. The harness is
`adra/context/evaluate.py`; the command is

```
python -m adra context evaluate --out docs/results/context/<name>.json [--arms a,b,...]
```

which writes `<name>.json` and its generated summary `<name>.md`. Read order: 06, 07,
**08**. Landing: [methodologies.md](./methodologies.md).

## Corpus and ground truth

A corpus folder (contract `adra-context` 1.0.0) holds `rules.jsonl` (rule units),
`tasks.jsonl` (one `ContextTask` per line: a query, its **applicable** rules with a reason
class, its near-duplicate distractors, a timestamp, an incident group and tags) and
`manifest.json` (version, seed, counts, split cutoff and the SHA-256 of both files; the
loader refuses a folder whose hashes do not match). The reason classes are `scope_match`,
`action_class`, `lexical_trigger`, `semantic_trigger` and `sequence_rule`. The bundled
corpus is synthetic; what it can and cannot show is in `adra/data/context_corpus/README.md`.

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

Rankings are cut only by the budget: BM25 and hybrid keep up to 400 candidates
(`parameters.depth`). Every arm records the state of each component (`on`, `off`,
`metadata`, `llm`, or `omitted: <reason>`) under `arms[].components`.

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

## Results file (`adra-context-results/1`)

| Key | Content |
|---|---|
| `format`, `name`, `contract` | `adra-context-results/1`, the run name, `adra-context 1.0.0` |
| `corpus` | name, version, `sha256` (the manifest hash), rule and task counts |
| `seed`, `bootstrap` | the seed; method, resamples, confidence 0.95 and seed of the bootstrap |
| `parameters` | budgets (4000, 8000), depth, tasks evaluated, estimator, matched reference, curve depths, trigger reasons |
| `arms` | per arm: name, its `MethodSpec`, the state of each component, omitted components, the embedder |
| `split` | cutoff, train, test and cold-start counts, reassigned and straddling groups, rules after the cutoff |
| `llm_components` | whether a model component ran, and the header and reranking states |
| `metrics` | `all`, `test`, `cold_start`, then arm, then metric: `mean`, `ci` [low, high], `n` |
| `matched` | per subset: reference arm, target tokens, and every arm's $k^\ast$ and mean tokens |
| `breakdowns`, `curves`, `comparisons` | as above |
| `run_info` | wall time and package versions: the only part that varies between two runs with the same seed |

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

The committed run on the synthetic corpus is `docs/results/context/synthetic-1.0.0.json`
with its summary `synthetic-1.0.0.md`.
