# 07 · The model catalog

`adra/data/models.json` is the one place where ADRA states model facts: ids, display names,
context windows, output limits and prices, plus the default model of each provider and role.
`adra/catalog.py` reads it; `config.py` holds no model literal.

Read order: 06, then **07**. Landing: [guides.md](./guides.md).

## The rule for a fact

A fact is in the catalog only when a primary source states it: the provider's own model or
pricing page, cited with its URL and the date it was read. Anything else is `null`. Each
entry carries `source`:

| `source` | Meaning |
|---|---|
| `verified-doc` | every non-null fact cites a provider page (`sources[]`: the fields, the URL, `read_on`, an optional note) |
| `config` | a model ADRA can route to (a provider default); its facts are all `null` |
| `api` | added by a live listing; facts are those the listing returns, prices stay `null` |

The Anthropic entries were read from
<https://platform.claude.com/docs/en/about-claude/models/overview> (ids, context windows,
output limits) and <https://platform.claude.com/docs/en/about-claude/pricing> (prices per
million tokens), on the date in the Read column. The pages read on 2027-01-01 list Opus 5.5 and
Sonnet 5.5 only in their All models table, with no id, so those two rows keep the ids read on 2026-12-17:

| Id | Context | Max output | In / out per MTok | Read |
|---|---|---|---|---|
| `claude-opus-5-6` | 1,000,000 | 128,000 | 4.00 / 20.00 | 2027-01-01 |
| `claude-sonnet-5-6` | 1,000,000 | 128,000 | 2.00 / 10.00 | 2027-01-01 |
| `claude-fable-5-2` | 1,000,000 | 128,000 | 8.00 / 40.00 | 2027-01-01 |
| `claude-opus-5-5` | 1,000,000 | 128,000 | 4.00 / 20.00 | 2026-12-17 |
| `claude-sonnet-5-5` | 1,000,000 | 128,000 | 2.00 / 10.00 | 2026-12-17 |
| `claude-haiku-5-5` | 1,000,000 | 128,000 | 0.10 / 0.50 (prompts up to 100,000 tokens; 0.50 / 2.50 above) | 2027-01-01 |

`line` (the model family) stays `null` in the data because the overview page directs readers
to the Models API for it; a live listing fills it. Older models are not in the data because
the pages read do not list their ids.

## Role defaults

`defaults` maps each provider to a model for the five roles (`plan`, `generate`, `critic`,
`judge`, `refute`). `Settings()` takes its default model from there, and
`Settings.role(role)` falls back to it when no `ADRA_MODEL_<ROLE>` override is set. The
Anthropic default for every role is `claude-haiku-5-5`, the lowest-cost current model in the
table above. The offline `mock` provider uses the same id as its label.

## Listing the catalog

```bash
python -m adra models                      # offline: the data file, no network call
python -m adra models --provider anthropic
python -m adra models --live               # merge the provider's model listing
```

From code: `adra.catalog.list_models(settings, provider=None, live=False)` returns a
`ModelCatalog` with one `ModelInfo` per model (the facts, `source`, `checked_at`, `sources`,
plus `available` and `availability_reason`) and one report per provider (`ok`, `skipped`,
`failed`, `unsupported`).

- **Availability** comes from the settings only: a provider key present (or a keyless
  provider such as a local server) makes a model available. The environment is never read
  by the catalog; `load_settings` read it once before.
- **Offline** (`live=False`, the default) makes no network call.
- **Live** calls the Anthropic Models API (`GET /v1/models`) with the run's key, no retries
  and a 10 s timeout. The listing overrides `display_name`, `line`, `context_window` and
  `max_output` and adds a source entry for the API; a model the data does not know is added
  with `source: api` and `null` prices. A failed listing keeps the data and reports
  `failed` with the reason; a provider without a key reports `skipped`; a provider without a
  listing reports `unsupported`.

Models named by the settings (`ADRA_MODEL`, `ADRA_MODEL_<ROLE>`) that the data does not hold
are listed with `source: config`, so the listing always shows what a run would use.

## Updating the data

Edit `adra/data/models.json` only from a provider page you have read: set the facts, add
the `sources` entry with the URL and the date, and keep `null` for anything the page does
not state. `tests/test_catalog.py` fails on a fact without a source, on a `config` entry with
a fact, and on a model literal in `config.py`.

## See also

- [03_multi-provider-routing.md](./03_multi-provider-routing.md) · per-role routing.
- [../adr/ADR-0003-owned-chatmodel-seam.md](../adr/ADR-0003-owned-chatmodel-seam.md) · the
  seam, and the 2026-12-17 amendment on role defaults.
