# 02 · Connector shapes (Protocols + dataclasses)

All platform access goes through one **`Protocol` family** (`adra/connectors/base.py`), so the same
skills run against a real platform or the offline emulator transparently (ADR-0008). This page is
the exact shape of those Protocols and the dataclasses they pass.

Landing: [data-contract.md](./data-contract.md).

## The Protocols

```python
@runtime_checkable
class RepoProvider(Protocol):
    name: str
    def list_pull_requests(self, state: str = "open") -> list[PullRequest]: ...
    def get_pull_request(self, number: int) -> PullRequest: ...
    def create_issue(self, title: str, body: str) -> Issue: ...                # gated write
    def comment_on_pull_request(self, number: int, body: str) -> str: ...      # gated write

@runtime_checkable
class DataProvider(Protocol):
    name: str
    def run_sql(self, sql: str) -> dict: ...   # -> {"columns": [...], "rows": [[...]]}
```

A new platform needs only a `Protocol`-conformant adapter. Implementations:
`GitHubRepo` · `AzureDevOpsRepo` · `EmulatorRepo` (RepoProvider); `DatabricksData` ·
`AzureMonitorData` · `EmulatorData` (DataProvider). The factories `get_repo_provider(binding)` /
`get_data_provider(binding)` wire them from a client binding dict.

## The connector registries (public names)

```python
from adra.connectors import DATA_CONNECTORS, REPO_CONNECTORS

REPO_CONNECTORS == ("github", "azure_devops", "emulator")   # get_repo_provider
DATA_CONNECTORS == ("databricks", "azure", "emulator")      # get_data_provider
```

Both are read-only tuples. The private names `_REPO` and `_DATA` are deprecated aliases of the
same tuples, removed in 0.10.0.

## Data connectors: `allow_external`, the read guard and `allow_write`

The data connectors are the `DATA_CONNECTORS` entries and `sql_tools.DatabricksCliData`
(`databricks_cli`). Each declares its query dialect:

| Connector | `name` | `dialect` | Leaves the machine | Constructor arguments of issue 54 |
|---|---|---|---|---|
| `DatabricksData` | `databricks` | `sql` | yes | `allow_external=False`, `allow_write=False` (keyword-only) |
| `AzureMonitorData` | `azure` | `kql` | yes | `allow_external=False`, `allow_write=False` (keyword-only) |
| `DatabricksCliData` | `databricks_cli` | `sql` | yes | `allow_external=False`, `allow_write=False` (keyword-only) |
| `EmulatorData` | `emulator` | `sql` | no | `allow_write=False` (keyword-only); a binding's `allow_external` is ignored |

`run_sql` checks a statement in this order:

1. **The read guard**, whatever `allow_external` says: `adra.connectors.readonly.check_sql(text)`
   or `check_kql(text)` by the connector's dialect returns `None` for one read statement or
   the reason for a refusal, and the connector raises `ReadOnlyViolation` (a
   `PermissionError`; its message never quotes the statement). The full rules are in
   [../security/01_read-only-default.md](../security/01_read-only-default.md).
2. **`allow_external`**, one meaning on every data connector that leaves the machine: false
   (the default) means the connector sends no query. Construction imports no client library,
   reads no environment variable, resolves no credential and builds no client; `run_sql`
   raises `ExternalCallsDisabled` (a `PermissionError` naming the setting) and `health()`
   returns `unavailable` with the same reason. True means read queries may be sent.
3. **The query** goes to the platform (the SDK client, the CLI, or the emulator's SQLite).

`allow_write` is never read from a binding, a tool, a skill or the environment: only a caller
that passes `allow_write=True` in code lifts step 1, and no ADRA code path does. It is a
read-only property set once at construction, `dialect` is read-only, and the guard applies the
class's fixed dialect. A binding's `allow_external` is the connector's
(`get_data_provider({"provider": "databricks", ..., "allow_external": true})`) and must be a
JSON boolean: a string such as `"false"`, a number or `null` raises `ValueError`, and so does a
non-bool constructor argument. `Settings.allow_external_calls` gates the command-running
tools, not the data connectors.

The refused names are public constants of `adra.connectors.readonly`:
`SQL_REFUSED_KEYWORDS`, `SQL_REFUSED_FUNCTIONS` and `SQL_REFUSED_FUNCTION_PREFIXES` (SQL),
`KQL_REFUSED_COMMANDS`, `KQL_REFUSED_PLUGINS`, `KQL_REFUSED_PLUGIN_PREFIXES`,
`KQL_REFUSED_OPERATORS` and `KQL_REFUSED_FUNCTIONS` (KQL); `require_flag(name, value)` is the
bool check the connectors use.

```python
from adra.connectors.readonly import check_kql, check_sql, dialect_of, guard

check_sql("SELECT a FROM t WHERE note = 'DROP TABLE t'")   # None: the keyword is data
check_sql("WITH x AS (SELECT 1) INSERT INTO t SELECT 1")   # a refusal reason
check_kql("AppTraces | where Message has '.drop' | take 5") # None
check_kql(".drop table AppTraces")                          # a refusal reason
dialect_of(provider)  # the provider's `dialect`, else "kql" for `azure`, else "sql"
```

## `PullRequest` (platform-agnostic)

```python
@dataclass
class PullRequest:
    number: int
    title: str
    source_branch: str
    target_branch: str
    diff: str = ""              # unified patch (GitHub) OR path-level change summary (Azure DevOps)
    files: list[str] = []
    author: str = ""
    body: str = ""
    url: str = ""
    git_state: dict | None = None   # optional synthetic git state for pr_eval (emulator/fixtures)
    ci: dict | None = None          # optional CI fixture / command
```

`to_dict()` returns a compact view (it logs `diff_len`, not the full diff). Note the
platform-specific `diff` semantics: GitHub serves a real unified patch; Azure DevOps serves a
path-level change summary (see
[../frameworks/02_httpx/02_azure-devops.md](../frameworks/02_httpx/02_azure-devops.md)).

## `Issue`

```python
@dataclass
class Issue:
    number: int
    title: str
    url: str = ""
```

## The `DataProvider` table shape

`run_sql` always returns `{"columns": [...], "rows": [[...]]}`, across Databricks SQL (ANSI),
Azure Log Analytics (**KQL**, same method name), and the emulator's SQLite. The uniform shape is
what lets the `experiment` probe runner stay platform-agnostic; the probe check follows the
provider's `dialect`, so an Azure Monitor binding runs KQL probes.

## The intake builders (connector → engine)

```python
code_review_intake(pr, ci_command=None) -> dict   # {diff, ci_command?, ci_fixture?}
pr_eval_intake(pr) -> dict                          # {source_branch, target_branch, diff, objective,
                                                     #  git_fixture?, bundle_fixture?}
```

These bridge the connector shape to the [intake contract](./01_intake-contracts.md): `pr.git_state`
becomes `git_fixture`; `pr.ci` becomes `ci_command` + `ci_fixture` (or `bundle_fixture`).

## Gated writes

`create_issue` / `comment_on_pull_request` are **writes**: each repository adapter's
`_require_write()` raises `PermissionError` unless `allow_external=True`. A data connector has
no such write: its `allow_external` opens reads only (above). See
[../security/02_gated-writes.md](../security/02_gated-writes.md).

## What this IS and is NOT

- **IS** one Protocol family with platform-agnostic dataclasses; adapters are interchangeable.
- **IS NOT** a leaky abstraction: except the documented `diff` difference (patch vs change
  summary), the skills don't know which platform they're on.

## See also

- [../frameworks/02_httpx/02_httpx.md](../frameworks/02_httpx/02_httpx.md): the REST adapters.
- [../frameworks/05_stdlib-emulator/01_the-emulator.md](../frameworks/05_stdlib-emulator/01_the-emulator.md):
  the offline implementations.
- [01_intake-contracts.md](./01_intake-contracts.md): what the builders produce.
