# 03 · `experiment`

A hypothesis-driven validation experiment in the house format: a hypothesis table (probability /
impact / probe), standalone SQL probes against the shared warehouse, and a synthesis that
**concludes only what the probe rows support**.

Landing: [use-cases.md](./use-cases.md). Code: `adra/skills/experiment.py`,
prompt `adra/prompts/experiment.md`.

## Input → grounding → output

| Stage | Detail |
|---|---|
| **Input** (intake) | `slug`, `question`, optional `date`, `version` (default 1), `probes: [{id?, sql, purpose?, fixture?}]` (`sql` holds KQL for an Azure Monitor provider) |
| **plan** | resolves the DataProvider (`Settings.data_provider`, CLI `--data`; `ReplayData` when every probe has a `fixture`; otherwise `DataProviderMissing` before grounding), then the model proposes probes from the question and the provider's schema (node `probe_plan`, ids `m01`...) |
| **ground** (deterministic) | one `probe_tools.run_probe(provider, spec)` per probe (tool `data_probe`) as `probe_<id>` |
| **generate** | after the probes; model returns `{title, hypotheses:[{id,hypothesis,probability,impact,probe}], design, synthesis}`; a failed probe reaches it marked `FAILED` with its reason |
| **output** | the page set `<date>-<slug>`: `<root>.md`, `<root>/vNN.md` (question, hypotheses, design, one row per probe), `<root>/synthesis.md`, one CSV asset per probe that ran; also the run's artifacts |

## Probe execution through a DataProvider (2026-12-17, I-21)

Every probe runs only through `DataProvider.run_sql` (`adra/tools/probe_tools.py`):

- a statement that is not one read-only statement is **refused** before it reaches the provider;
- a failure is recorded with its kind (`refused`, `permission`, `timeout`, `cli_error`, `error`)
  and reason, `ran=False`, and no `rows` key: never zero rows;
- a permission failure carries `unverifiable_no_access` with the 8-point access `PREFLIGHT`;
- providers: the emulator's seeded warehouse (`EmulatorData`), `sql_tools.DatabricksCliData`
  (the `databricks` CLI), the Databricks SDK connector (`DatabricksData`), the Azure Monitor
  connector (`AzureMonitorData`, KQL), or `ReplayData` for captured fixtures. The former
  `sql_tools.sql_probe` is a deprecated wrapper.

## The read guard and `allow_external` on a probe (2026-12-21, issue 54)

- **One check for probes and connectors.** `probe_tools.refusal(statement, dialect)` is the data
  connectors' read guard (`adra.connectors.readonly`): `check_sql` for a SQL provider
  (Databricks, the CLI connector, the emulator, `ReplayData`) and `check_kql` for Azure Monitor.
  The dialect is the provider's `dialect` attribute (`dialect_of`), so an Azure Monitor binding
  runs KQL probes such as `AppTraces | where SeverityLevel >= 3 | count`, and a control command
  (`.drop table T`), several statements or an `evaluate python(...)` is refused before it
  reaches the provider.
- **SQL rules.** One statement, first keyword `SELECT`, `WITH`, `SHOW`, `DESCRIBE`, `DESC`,
  `EXPLAIN`, `VALUES` or `TABLE`, no write or control keyword (`INTO` included) outside string
  literals and quoted identifiers. A keyword inside a literal or an identifier such as
  `updated_at` is data. A column named like a refused keyword is quoted (`` `load` ``); the
  function `replace()` is refused (use `regexp_replace` or `translate`). The full rules:
  [../security/01_read-only-default.md](../security/01_read-only-default.md).
- **A closed connector is a refusal, not a missing grant.** A connector built with
  `allow_external=False` (the default) sends nothing and raises `ExternalCallsDisabled`; the
  probe is recorded with kind `refused`, a reason that names the setting, and no access preflight
  or `unverifiable_no_access` finding, because no grant was ever asked. Open the binding
  (`allow_external: true`) to run read probes on a remote warehouse.
- **No write.** The experiment skill never passes `allow_write`, and a binding cannot set it:
  even an opened connector refuses a write statement.

## The rubric items it enforces

| id | severity · kind | what it catches |
|---|---|---|
| `unverifiable_no_access` | MAJOR · deterministic | "no access" concluded without exhausting the profile/warehouse/grants preflight |
| `conclusion_beyond_evidence` | MAJOR · semantic | a conclusion the probe rows don't support; record discarded hypotheses too |
| `unverified_claim` | MAJOR · deterministic (cross-cutting) | a cause asserted without a second method |
| `overclaim_language` | MAJOR · semantic | "detect/predict/guarantee/prevent" framing |
| `language_leak` | BLOCKER · deterministic (cross-cutting) | English-only + no AI-session leak |

The critic specifically links the draft text to grounding: if the draft says "no access" /
"permission denied" and the matching `sql_probe` returned no rows but carries a `preflight`, the
`unverifiable_no_access` blocker fires.

## Worked example (offline demo)

A single probe `SELECT count(*) FROM prod_orders_fulfilment.refined.order_stream` with a fixture of
`[["130000000"]]` → grounding has one probe, 1 row; the synthesis concludes only what that row
supports → **accepted**.

## Invoke

```bash
adra experiment spec.json          # offline (fixtures); add --external for live SQL
python scripts/run_experiment.py spec.json --external
```

Spec shape: see [02_the-cli.md](../guides/02_the-cli.md) and
[../data-contract/01_intake-contracts.md](../data-contract/01_intake-contracts.md).

## What this IS and is NOT

- **IS** a refutation-minded validation experiment: probe first, conclude only from the rows,
  record what you discarded.
- **IS NOT** a model "explaining" an anomaly from priors. A conclusion needing live data you don't
  have must say so and stop (`conclusion_beyond_evidence`).

## See also

- [../frameworks/03_databricks-sdk/01_usage-and-safety.md](../frameworks/03_databricks-sdk/01_usage-and-safety.md):
  the live read-only `DataProvider`.
- [../data-contract/04_missing-and-outlier-data.md](../data-contract/04_missing-and-outlier-data.md):
  the access preflight + degrade lanes.
- [../methodologies/04_deterministic-first.md](../methodologies/04_deterministic-first.md)
