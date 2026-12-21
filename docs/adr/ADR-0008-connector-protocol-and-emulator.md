# ADR-0008 · Connector `Protocol` + offline emulator as a real backend

**Status:** Accepted (GitHub connector + emulator implemented 2026-06-26; ADO/Databricks/Azure adapters next)

## Context
ADRA must reach real platforms (GitHub, Azure DevOps, Databricks, Azure) *and* run a complete
flow offline for demos, tests, and air-gapped reproducibility, without the engine knowing
which it is talking to.

## Decision
All platform access goes through one connector `Protocol` family (`RepoProvider`,
`DataProvider`, `CIProvider`, `WikiProvider`, `BoardProvider`) + a factory wired from a
client binding. Adapters: GitHub via a **thin REST client over `httpx`** (read PRs + diff,
issues, comments; writes gated), githubkit/GraphQL optional later for line-level review
composition; Azure DevOps via **raw REST 7.1 over `httpx`**; Databricks via
**`databricks-sdk` + CLI subprocess** (bundles); Azure via **`azure-identity` +
`azure-monitor-query` + `azure-mgmt-resourcehealth` + `azure-storage-blob`**. A self-contained
**emulator** (synthetic git repos + PRs + wiki + boards + CI + SQLite warehouse) implements
the same Protocol so the full flow runs offline. Read-only by default; every write is gated.

## Consequences
- The same skills run against a real platform or a synthetic one (config flip).
- The public demo and the test fixtures use the emulator: no external dependency, no toy.
- A `Protocol`-conformant adapter is the only thing a new platform needs.
- Implemented in v0.03.000: the connector Protocol + factory, the **real GitHub** adapter
  (`adra github-review owner/repo PR#`, read-only by default), and the **emulator**
  (4 multi-industry synthetic PRs + a seeded SQLite warehouse). ADO/Databricks/Azure next.

## Amendment 2026-12-17 (issue 40): the pull request lifecycle and the DataProvider path
- `RepoProvider` reads a full pull request model (SHAs, draft flag, status, reviewers with
  votes, threads, iterations, line-level diff, checks, browser URL) through `list_threads`,
  `list_iterations`, `get_diff` and `get_checks`.
- Every write is listed in `WRITE_OPERATIONS` (`post_comment`, `vote`, `complete`,
  `set_auto_complete`, `create_pull_request`, `link_work_item`, `create_issue`, `publish`), is
  refused without `allow_external` and a credential, and is never called by a skill: a run
  proposes `DraftComment` objects and a page set; the caller posts or publishes behind its own
  gate. `comment_on_pull_request` is a deprecated wrapper over a draft plus `post_comment`. An
  operation a platform lacks raises `OperationUnsupported`.
- The Azure DevOps and GitHub adapters share one transport (`adra/connectors/transport.py`):
  retry with backoff for idempotent calls only, `Retry-After` honored, paging with a reported
  cap.
- Data reaches a skill only through `DataProvider.run_sql` (`Settings.data_provider`):
  experiments, the three skeleton data skills and the data registry tools. Without one, a run
  that needs data stops at plan with `DataProviderMissing`.
- The emulator implements every write in memory (it records each call), a later revision of a
  pull request (`push_revision`, the binding `revision`), thread status changes, and a
  read-only warehouse with run-log and daily-cost tables, so the whole lifecycle runs offline.

## Amendment 2026-12-21 (issue 54): one meaning of `allow_external` for data connectors, the read guard and `allow_write`
- **Data connectors** are the entries of `adra.connectors.DATA_CONNECTORS` (`databricks`,
  `azure`, `emulator`) and `adra.tools.sql_tools.DatabricksCliData`. The repository connectors
  (`REPO_CONNECTORS`: `github`, `azure_devops`, `emulator`) keep `allow_external` as their
  write gate, unchanged.
- **`allow_external` has one meaning on every data connector.** False (the default) means the
  connector sends no query: it imports no client library, reads no environment variable,
  resolves no credential, builds no client and starts no process; `run_sql` raises
  `ExternalCallsDisabled` and `health()` is `unavailable`, both naming the setting. True means
  read queries may be sent. It never opens writes. The emulator does not leave the machine and
  ignores it.
- **The read guard holds on every data connector, whatever `allow_external` says**, and runs
  before it and before any client: `adra.connectors.readonly.check_sql(text)` and
  `check_kql(text)` return `None` for one allowed read statement or the reason for a refusal
  (never quoting the statement), and `guard()` raises `ReadOnlyViolation`. SQL: one statement
  whose first keyword is `SELECT`, `WITH`, `SHOW`, `DESCRIBE`, `DESC`, `EXPLAIN`, `VALUES` or
  `TABLE`, with no write or control keyword (`SQL_REFUSED_KEYWORDS`, `INTO` included) as a
  token outside string literals and quoted identifiers, read under each lexing the engines use
  (backslash escapes, dollar quoting, SQLite `[name]` identifiers, Spark's and SQLite's ends
  of a `--` comment); no call of a side-effecting function (`SQL_REFUSED_FUNCTIONS`, `ai_*`,
  `read_*`) or of a quoted or computed name; no `USING` followed by a literal, prefixed or
  not; no optimizer hint (`/*+`) or executable comment (`/*!`). KQL: one query with no
  control command, no `evaluate` of a plugin that runs code, calls another service (`ai_*`
  plugins included) or reads a storage container (`infer_storage_schema`), or behind a hint
  the guard cannot read, no `externaldata`, no cross-resource function (`arg()` included), no
  `~~~` outside a literal and no lone carriage return. Both dialects refuse a control
  character other than tab, LF and CR, and U+0085, U+2028, U+2029, anywhere, and both checks
  are linear in the length of the text.
  The experiment probes use the same check (`probe_tools.refusal`, SQL or KQL by the
  provider's dialect), so an Azure Monitor binding runs KQL probes.
- **`allow_write`** is a separate, keyword-only constructor argument of every data connector,
  false by default. Only a caller that passes `allow_write=True` in code lifts the read guard;
  no ADRA code path passes it, and a binding, a tool, the experiment skill and the environment
  never set it. It is a read-only property set once at construction, and the guard applies the
  connector class's fixed dialect. `allow_external` and `allow_write` must be bools
  (`ValueError` otherwise, so a binding's `"false"` never opens a connector).
- The `adra-applied` skill scripts that send SQL (`sql_probe.py`, `preflight.py`) apply the
  same guard through a vendored, byte-equal copy (`scripts/_readonly.py`), checked by a test.
- The connector registries and the secret patterns are public: `DATA_CONNECTORS`,
  `REPO_CONNECTORS` and `adra.rules_pack.secret_patterns()`. The private names `_DATA`,
  `_REPO` and `_SECRETS` stay as aliases until 0.10.0.
- The guard is a second line of defence: a data connector is still backed by a read-only grant
  at the platform.
