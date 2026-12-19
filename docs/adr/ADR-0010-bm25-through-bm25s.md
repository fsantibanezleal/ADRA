# ADR-0010 · BM25 through the `bm25s` package, Lucene variant, in the `context` extra

**Status:** Accepted

## Context
Context assembly (`adra/context`, issue 41) ranks rule units against a task with BM25, alone
(the `bm25` arm) and as one of the two components of hybrid retrieval. BM25 is a published
scoring function (Robertson and Zaragoza, "The Probabilistic Relevance Framework: BM25 and
Beyond", Foundations and Trends in Information Retrieval, 2009,
DOI 10.1561/1500000019), but it has several variants that differ in the inverse document
frequency and in the term-frequency saturation (Kamphuis, de Vries, Boytsov and Lin, "Which
BM25 Do You Mean? A Large-Scale Reproducibility Study of Scoring Variants", ECIR 2020,
LNCS pp. 28-34, DOI 10.1007/978-3-030-45442-5_4). Writing the scorer by hand would be a
substitute for a shared component; the engine needs a maintained package with a named
variant.

Packages read on PyPI on 2026-12-19:

| Package | Latest version | Released | Licence | Notes |
|---|---|---|---|---|
| `bm25s` | 0.3.17 | 2026-11-27 | MIT (PyPI classifier) | Eager sparse scoring on NumPy; Lucene, Robertson, ATIRE, BM25L and BM25+ variants; requires only `numpy` (Lu, "BM25S: Orders of magnitude faster lexical search via eager sparse scoring", arXiv 2407.03618; https://github.com/xhluca/bm25s) |
| `rank-bm25` | 0.2.2 | 2022-02-16 | Apache 2.0 | No release for almost five years |

## Decision
- BM25 runs through `bm25s` (`adra/context/retrieval.py`, `BM25Ranker`), declared in the
  new `context` extra as `bm25s>=0.3,<0.4` with `numpy>=2.1`. Version 0.3.17 is the one
  installed and tested.
- The variant is `method="lucene"`, recorded as `bm25_variant` in every selection's method
  parameters. Its term weight is
  $\mathrm{idf}(t) = \ln\!\big(1 + \frac{N - n_t + 0.5}{n_t + 0.5}\big)$ times
  $\frac{f_{t,d}}{f_{t,d} + k_1\,(1 - b + b\,|d|/\mathrm{avgdl})}$, with the defaults
  $k_1 = 1.5$ and $b = 0.75$ (both `MethodSpec` parameters). The equation, every symbol and
  the failure modes are on `docs/methodologies/07_hybrid-retrieval.md`.
- ADRA owns the tokenizer, not the package: Unicode NFKD accent folding, lower case, ASCII
  letter and digit runs, English and Spanish stopwords, no stemming and no typo correction.
  The same tokens feed BM25 and the corpus checks, so a claim such as "this paraphrase shares
  no token with its rule" is checked with the tokenizer that ranks.
- Scores are rounded to 6 decimals and ties broken by rule id, so a ranking is reproducible
  across float kernels.
- The package is imported only inside `BM25Ranker`; without the extra, building a ranker
  raises `ContextExtraMissing`, which names the extra. The scope decision table, the static
  set and the evaluation harness need nothing beyond the core.

## Consequences
- A BM25 ranking names its package, version (in the results' `run_info`), variant and
  parameters, so it can be reproduced or compared with another implementation.
- A misspelled word does not match its correct form: BM25 here makes no claim about typos.
  The evaluation reports recall on the `typo` tag separately.
- `bm25s` is a young package (0.x). The upper bound `<0.4` keeps an API change from
  arriving unreviewed; moving the bound is a change of this ADR.
