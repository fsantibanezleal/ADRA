# ADR-0011 · Local dense embeddings: `fastembed` with a multilingual ONNX model

**Status:** Accepted

## Context
Hybrid retrieval in context assembly (`adra/context`, issue 41) needs a dense component: a
task often names a rule's situation in other words than the rule (a paraphrase, Spanish
instead of English), and BM25 cannot match a word that is not there. The dense component
must run locally and offline after one download (rule corpora are private), on a CPU, in
English and Spanish, and behind a seam so that tests use a deterministic double and the
model is a setting, not a constant.

Read on 2026-12-19:

- `fastembed` 0.10.0 (PyPI, released 2026-12-14, licence expression Apache-2.0, Python
  3.11 or later; https://github.com/qdrant/fastembed): text embeddings through ONNX Runtime
  on the CPU, no PyTorch. Installed with it: `onnxruntime` 1.32.0 (MIT), `tokenizers`
  0.23.3, `huggingface_hub` 2.8.0 (Apache-2.0), `numpy` 2.5.5.
- The multilingual text models in fastembed 0.10.0's supported-model listing
  (`TextEmbedding.list_supported_models()`):

| Model | Dimensions | Licence | Download | ONNX source |
|---|---|---|---|---|
| `sentence-transformers/paraphrase-multilingual-mpnet-base-v2` | 768 | Apache-2.0 | 1.0 GB | `Xenova/paraphrase-multilingual-mpnet-base-v2`, `onnx/model.onnx` |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 384 | Apache-2.0 | 0.22 GB | `Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q` (quantized) |
| `intfloat/multilingual-e5-large` | 1024 | MIT | 2.24 GB | `Qdrant/multilingual-e5-large-onnx`; queries and passages need `query: ` and `passage: ` prefixes |
| `minishlab/potion-multilingual-128M` | 256 | MIT | 0.51 GB | static embeddings (no transformer at query time) |

- Model card of the chosen model,
  https://huggingface.co/sentence-transformers/paraphrase-multilingual-mpnet-base-v2:
  Apache-2.0, 768-dimensional vectors, mean pooling, 50 languages, `max_seq_length` 128 in
  its sentence-transformers configuration, trained with sentence-transformers (Reimers and
  Gurevych, "Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks", EMNLP 2019,
  arXiv 1908.10084). The multilingual paraphrase models follow the same authors' "Making
  Monolingual Sentence Embeddings Multilingual using Knowledge Distillation" (EMNLP 2020,
  pp. 4512-4525, DOI 10.18653/v1/2020.emnlp-main.365).

## Decision
- The dense component runs through `fastembed` (`adra/context/embeddings.py`,
  `FastEmbedEmbedder`), declared in the `context` extra as `fastembed>=0.10,<0.11`.
- The default model is `sentence-transformers/paraphrase-multilingual-mpnet-base-v2`:
  the largest Apache-2.0 multilingual model in the listing that needs no input prefixes, and
  whose ONNX export is not quantized. fastembed cuts its input at 512 word pieces (the
  tokenizer configuration of the ONNX export), so a whole rule unit is embedded, where the
  quantized MiniLM export cuts at 128.
- The model and its cache directory are settings (`ContextSettings.embedding_model`,
  `ContextSettings.model_cache_dir`), read from `ADRA_CONTEXT_EMBEDDING_MODEL` and
  `ADRA_CONTEXT_MODEL_CACHE` once, when `load_context_settings()` builds the settings, and
  never during a run. Weights download once into the cache directory; the model loads on the
  first embedding call, not when the embedder is built.
- Vectors are L2-normalized and cached by the SHA-256 of the text; similarities are rounded
  to 6 decimals before ranking, with ties broken by rule id. Every selection records the
  embedder name (`fastembed:<model>`) in its method parameters.
- `EMBEDDER_BACKENDS` holds `fastembed` only. The deterministic hashing embedder the tests
  use lives in `tests/context/_context_doubles.py`, is never importable from the package,
  and a hygiene test checks that.

## Consequences
- A first dense call downloads about 1 GB into the configured cache and takes about a
  minute to load and embed on a laptop CPU; later runs read the cache.
- Units longer than 128 word pieces are embedded past the length the model card's
  configuration uses; the synthetic units are short, and a team with long rule pages should
  split them into units or measure the effect on its own corpus.
- A team can switch to another fastembed model by setting `ADRA_CONTEXT_EMBEDDING_MODEL`.
  A model that needs prefixes (such as the E5 family) is not handled by this ADR: the
  embedder sends the text as it is.
- The dense component is a similarity measure, not an applicability test: it finds the
  paraphrase of a situation and also the near-duplicate variant of a rule whose scope does
  not hold. The scope layer, not the embedder, removes the latter.
