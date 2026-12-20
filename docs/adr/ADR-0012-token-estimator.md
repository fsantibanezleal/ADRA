# ADR-0012 · Token estimator: an offline character ratio by default, the provider's counter on request

**Status:** Accepted

## Context
Context assembly (`adra/context`, issue 41) fills a token budget: the mandatory set first,
then ranked units, each kept whole or dropped. The budget, the fail-closed decision (the
pinned rules alone exceed the budget) and every token metric of the evaluation depend on how
a unit's tokens are counted. An exact count depends on the tokenizer of the model that will
read the context, which ADRA does not know offline and which changes between model
generations.

Sources read on 2026-12-19:

- OpenAI, "What are tokens and how to count them?",
  https://help.openai.com/en/articles/4936856-what-are-tokens-and-how-to-count-them: "1
  token is approximately 4 characters" for English text, stated as an estimate; other
  languages have other ratios.
- Anthropic, "Token counting", https://platform.claude.com/docs/en/build-with-claude/token-counting:
  the Messages token-counting endpoint (`POST /v1/messages/count_tokens`,
  `client.messages.count_tokens` in the SDK) is free to use and limited in requests per
  minute by usage tier; its count "is an estimate"; and "Claude 4.7 and later models ...
  use a newer tokenizer. The same input text produces approximately 30 percent more tokens
  than on earlier models."

## Decision
- A `TokenEstimator` protocol (`adra/context/tokens.py`) with `name`, `method`, `live` and
  `count(text)`. Every `ContextSelection` records the estimator (`estimator.name`,
  `estimator.method`, `estimator.live`), and every results file records it under
  `parameters.estimator`, so no token number is read without what produced it.
- The offline default is `CharsPerTokenEstimator` (`chars_per_token_4`):
  $\mathrm{tokens}(u) = \lceil |u| / 4 \rceil$ over the Unicode code points of the text a
  selection loads for a unit (`render_unit`: title, blank line, body). The ratio is a
  constructor parameter for a team that measured its own.
- The live estimator `AnthropicTokenEstimator` (`anthropic_count_tokens:<model>`) calls the
  token-counting endpoint through the `anthropic` SDK of the `llm` extra, with the key of
  the ADRA settings and the catalog's default Anthropic model unless another is given, and
  caches each distinct text by its SHA-256. It is chosen with
  `ADRA_CONTEXT_TOKEN_ESTIMATOR=anthropic`, read once when the settings are built; without
  an Anthropic key the offline estimator is used and the settings carry a note saying so.

## Consequences
- Offline selections and the committed evaluation results are reproducible byte for byte:
  the estimator is a pure function of the text.
- The offline count is an estimate. Spanish text, identifiers and code tokenize at other
  ratios, and newer Claude tokenizers produce about 30 % more tokens than older ones for the
  same text, so a budget set in offline tokens can under-count what a model reads. A team
  that runs close to a model's limit should select with the live estimator for that model.
- The live count includes the framing of one user message, so it slightly over-states a
  unit; that errs on the safe side of a budget.
- Token numbers from two estimators are not comparable; the results name the estimator so
  that a reader does not compare them.
