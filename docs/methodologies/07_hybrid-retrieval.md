# 07 · Hybrid retrieval with reciprocal rank fusion, contextual headers and listwise reranking

The ranking step of context assembly (`adra/context`): after the scope decision table of
page 06 has fixed the mandatory set M and removed the rules whose scope fails, rank the rest
of the corpus against the task text. The `hybrid` method combines a lexical ranking (BM25)
and a dense ranking (multilingual embeddings) by reciprocal rank fusion, over unit texts
that carry a contextual header, and can rerank the head of the fused list with a chat model
reading candidates in sliding windows. Each component can be switched off, and a component
that cannot run (no model configured) is recorded as omitted, never skipped silently.

Read order: 06, **07**, 08. Landing: [methodologies.md](./methodologies.md). Code:
`adra/context/retrieval.py`, `adra/context/embeddings.py`, `adra/context/rerank.py`,
`adra/context/selection.py`. Decisions: ADR-0010 (BM25 package), ADR-0011 (embedding
library and model), ADR-0012 (token estimator).

## Pipeline

1. **Pool.** With the scope layer, every unit not in M whose scope does not fail; without
   it, every unit.
2. **Unit text.** $x_r = h_r \,\Vert\, \mathrm{title}_r \,\Vert\, \mathrm{body}_r$, where
   $h_r$ is the contextual header (below) or empty.
3. **Component rankings.** BM25 over the tokens of $x_r$; cosine similarity of embeddings of
   $x_r$ and of the task text. Each keeps its best `depth` candidates.
4. **Fusion.** Reciprocal rank fusion of the component rankings.
5. **Reranking.** The first `rerank_depth` fused candidates are reordered listwise by a chat
   model; the rest keep their fused order.
6. **Budget.** M first, then the candidates in order, whole units only (page 06).

## Tokenization

Shared by BM25 and every corpus check: Unicode NFKD normalization, combining marks removed
(so "ejecución" and "ejecucion" are one token), lower case, runs of ASCII letters and digits
as tokens (`_`, `-`, `.` and `/` split), and an English plus Spanish stopword list removed.
There is **no stemming and no typo correction**: "migration" does not match "migrations"
and a misspelled word does not match its correct form. The dense component is the one that
can bridge those gaps, and the evaluation reports the `typo` and `bilingual` tags
separately so that no claim rests on the average.

## BM25

The Lucene variant (Kamphuis, de Vries, Boytsov and Lin, ECIR 2020,
DOI 10.1007/978-3-030-45442-5_4), through `bm25s` (Lu, arXiv 2407.03618):

$$
\mathrm{BM25}(q, d) = \sum_{t \in q} \mathrm{idf}(t)\,
\frac{f_{t,d}}{f_{t,d} + k_1\left(1 - b + b\,\frac{|d|}{\mathrm{avgdl}}\right)},
\qquad
\mathrm{idf}(t) = \ln\!\left(1 + \frac{N - n_t + 0.5}{n_t + 0.5}\right)
$$

- $q$: the set of distinct query tokens (each term counted once);
- $d$: a unit text in the pool, as tokens; $|d|$ its length in tokens;
- $f_{t,d}$: the number of times token $t$ occurs in $d$;
- $N$: the number of units in the pool; $n_t$: the number of units containing $t$;
- $\mathrm{avgdl}$: the mean $|d|$ over the pool;
- $k_1 \ge 0$: term-frequency saturation (default 1.5); $b \in [0, 1]$: length
  normalization (default 0.75).

Only units with a positive score are ranked (a unit sharing no token with the query is not
a BM25 candidate). Scores are rounded to 6 decimals; ties are broken by rule id. Source:
Robertson and Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond",
Foundations and Trends in Information Retrieval, 2009, DOI 10.1561/1500000019.

## Dense similarity

$$\mathrm{dense}(q, d) = \frac{\mathbf{v}_q}{\lVert \mathbf{v}_q \rVert} \cdot \frac{\mathbf{v}_d}{\lVert \mathbf{v}_d \rVert}$$

where $\mathbf{v}_q$ and $\mathbf{v}_d$ are the embeddings of the task text and of the unit
text from the configured model (default
`sentence-transformers/paraphrase-multilingual-mpnet-base-v2`, 768 dimensions, through
`fastembed` and ONNX Runtime on the CPU; ADR-0011). Every unit of the pool is scored;
similarities are rounded to 6 decimals and ties broken by rule id. Vectors are cached by the
SHA-256 of the text, so a unit is embedded once per process.

## Reciprocal rank fusion

$$\mathrm{RRF}(d) = \sum_{c \in C(d)} \frac{1}{k + \mathrm{rank}_c(d)}$$

- $C(d)$: the components (BM25, dense) whose ranking contains $d$;
- $\mathrm{rank}_c(d)$: the 1-based rank of $d$ in component $c$;
- $k$: the smoothing constant, $k = 60$ as in Cormack, Clarke and Buttcher, "Reciprocal Rank
  Fusion outperforms Condorcet and individual Rank Learning Methods", SIGIR 2009,
  DOI 10.1145/1571941.1572114.

Ties are broken by the best (smallest) component rank, then by rule id. With one component
switched off, RRF keeps that component's order. Every candidate records its BM25 score and
rank, its dense score and rank, its fused score and rank, and its reranked position.

## Contextual headers

Anthropic's Contextual Retrieval (2024, https://www.anthropic.com/engineering/contextual-retrieval)
prepends to each chunk a short, chunk-specific context written by a model before both BM25
indexing and embedding. ADRA offers two header modes (`MethodSpec.headers`):

- `metadata` (the offline default): built from the unit's own metadata, with no model call:
  `[<source_kind>] <path>: <heading trail>. Scope: <dimensions and values>. Pinned hard rule.`
  It tells the rankers what the unit is and where it applies, but it is **not** the
  published recipe: it adds no information beyond the unit's fields.
- `llm`: the published recipe. The prompt of the recipe (the whole source document, the
  chunk, "Please give a short succinct context to situate this chunk within the overall
  document for the purposes of improving search retrieval of the chunk") goes through ADRA's
  chat model seam (`invoke_text`, node `document`, the catalog's `generate` role). The
  source document is the text of every unit with the same path, in id order, cut at 24,000
  characters. Headers are cached by the SHA-256 of prompt version, model id, document and
  chunk, in memory and optionally as one JSON file per hash (`ADRA_CONTEXT_HEADER_CACHE`).
  Without a configured model the mode falls back to metadata headers and the selection
  records `omitted: no model configured for header generation`.
- `none`: no header (the `-no_headers` ablation).

## Listwise reranking (RankGPT)

Sun et al., "Is ChatGPT Good at Search? Investigating Large Language Models as Re-Ranking
Agents", EMNLP 2023, pp. 14918-14937, DOI 10.18653/v1/2023.emnlp-main.923; reference code
https://github.com/sunnweiwei/RankGPT.

Let $n = \min(\text{rerank\_depth}, \text{number of fused candidates})$, window $w$ and step
$s \le w$. If $n \le w$ there is one window $[0, n)$. Otherwise the windows are, bottom
first,

$$[\,n - w - j s,\ n - j s\,), \qquad j = 0, 1, \ldots, \left\lfloor \frac{n - w}{s} \right\rfloor,$$

followed by a last window $[0, w)$ when the previous one does not start at 0 (the reference
loop leaves the top positions out in that case; here they are always reranked). Windows
overlap, so a relevant unit found low can climb to the top through successive windows.

Each window is one model call (`invoke_text`, node `judge`, the catalog's `judge` role): the
units are numbered `[1]` to `[m]` (each cut to 300 words) and the model is asked for the
identifiers in descending relevance, `[] > []`, with the reference prompt. The answer is
parsed by the published rule (`clean_response`, `remove_duplicate`, `receive_permutation`):
every non-digit becomes a space, the numbers become 0-based indices, duplicates are removed
keeping the first, indices outside the window are dropped, and the missing indices are
appended in their original order. Each window is recorded as:

- `valid`: the answer was a permutation as given;
- `repaired`: the published rule changed it (with `rerank_on_invalid = "reject"` a repair is
  refused instead, and the window keeps its input order, recorded as `rejected`);
- `rejected`: no usable identifier; the window keeps its input order.

The record (calls, repaired, rejected, every window) is stored in the selection's method
parameters (`rerank_record`). Without a configured model the step is recorded as
`omitted: no model configured for reranking`.

## Parameters

| Parameter (`MethodSpec`) | Default | Meaning |
|---|---|---|
| `bm25`, `dense` | `true`, `true` | the two retrieval components (at least one) |
| `headers` | `metadata` | `none`, `metadata` or `llm` |
| `rerank` | `true` | listwise reranking of the fused head |
| `depth` | 100 (the harness uses 400) | candidates kept per component and after fusion |
| `rrf_k` | 60 | the RRF constant $k$ |
| `bm25_k1`, `bm25_b` | 1.5, 0.75 | BM25 saturation and length normalization |
| `rerank_depth` | 40 | fused candidates sent to the reranker |
| `rerank_window`, `rerank_step` | 20, 10 | window $w$ and step $s$ |
| `rerank_on_invalid` | `repair` | `repair` by the published rule or `reject` the window |
| `scope_layer` | `true` | the scope decision table as the mandatory layer (page 06) |

Settings outside the method (read once by `load_context_settings`): the embedding model
(`ADRA_CONTEXT_EMBEDDING_MODEL`) and its cache directory (`ADRA_CONTEXT_MODEL_CACHE`), the
header cache (`ADRA_CONTEXT_HEADER_CACHE`), the token estimator
(`ADRA_CONTEXT_TOKEN_ESTIMATOR`), and the ADRA provider settings that decide whether a model
exists for headers and reranking.

## Failure modes

- **Applicability is not relevance.** Both rankers measure similarity to the task text. A
  rule that applies because of the task's scope (an environment guard, a workspace
  convention) may share nothing with the text; without the scope layer, such rules are
  found only by chance. The evaluation reports recall per reason class for this reason.
- **Near-duplicate variants.** Two variants of one rule, scoped to different repositories,
  have nearly the same text and nearly the same score; only the scope layer tells them
  apart.
- **No stemming, no typo correction in BM25.** Inflections and typos defeat it; the dense
  component may recover them, and the `typo` tag measures whether it does.
- **Long units.** The default model's card configures 128 word pieces; fastembed embeds up
  to 512. Very long pages should be split into units before indexing.
- **Model-dependent components.** LLM headers and reranking cost calls, can change with the
  model version, and are recorded with the model id. A reranker answer is never trusted as
  given: each window's parse status is recorded, and a run whose windows are mostly
  `rejected` reranked nothing.
- **Offline runs.** With no model configured, `hybrid` and `hybrid-no_rerank` rank the same
  way (the reranker is omitted), and `llm` headers fall back to metadata headers. The
  results file says so under `llm_components`.

## How to use it on your own corpus

1. Install the extra: `pip install adra[context]` (BM25 and the local embedding model).
2. Choose where the model weights go: `ADRA_CONTEXT_MODEL_CACHE=<folder>`; the first dense
   call downloads about 1 GB there.
3. Put the corpus in a folder (`rules.jsonl`, one `RuleUnit` per line) and select:

   ```
   python -m adra context select --corpus path/to/folder --method hybrid+scope \
       --query query.json
   ```

   Use `--method bm25+scope` where no model download is possible, and the `-no_<component>`
   arms to check what each component adds.
4. For model headers and reranking, configure a provider key as for any ADRA run; the
   catalog's `generate` and `judge` roles pick the models.
5. Measure on labelled tasks with the protocol of page 08 before trusting a configuration.

## Results on the synthetic corpus

`docs/results/context/synthetic-1.0.0.md` holds every arm (BM25 and hybrid, with and
without the scope layer, and the four ablations of hybrid with and without the layer) with
paired bootstrap intervals; it is generated from the results JSON by the harness and never
edited by hand. Read it with the corpus limits of `adra/data/context_corpus/README.md`.
