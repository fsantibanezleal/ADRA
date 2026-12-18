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
