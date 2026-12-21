# 01 · Read-only by default

ADRA is **dry-run / read-only out of the box.** No deterministic tool runs an external command and
no connector writes unless external calls are explicitly enabled. This is the single most important
safety property: you can point ADRA at a repo/PR/warehouse and it will *read and reason*, never
*act*, until you opt in.

Landing: [security.md](./security.md).

## The `allow_external` gate

`Settings.allow_external_calls` defaults to `False` (`adra/config.py`); set it with
`ADRA_ALLOW_EXTERNAL=1` or the CLI's `--external`. It gates the tools that start a command.
With it off:

| Tool | Behavior when off |
|---|---|
| `ci_tools.run_ci_command` | `ran=False, reason="external calls disabled (dry-run); pass allow_external=True"`; the CI command is **not executed** |
| `bundle_tools.bundle_validate` | same: `databricks bundle validate` not run |
| `sql_tools.sql_probe` (deprecated) | `ran=False` unless `allow_external` **and** a `warehouse_id`; replays a `fixture` if given, else returns the access preflight; a statement the read guard refuses is never run or replayed |

Each connector carries its own `allow_external` (a constructor argument, or the binding's
field when a factory builds it). A repository connector's `_require_write()` raises
`PermissionError` on any write while it is false (see [02_gated-writes.md](./02_gated-writes.md)).
A data connector gives it the meaning of the next section.

Reads (fetching a PR + diff, listing PRs, replaying fixtures, running `git` inspection on a local
repo path) work without the gate; **actions** do not.

## Data connectors: one meaning of `allow_external`, and the read guard (issue 54)

The data connectors are `adra.connectors.DATA_CONNECTORS` (`databricks`, `azure`, `emulator`)
and `sql_tools.DatabricksCliData`. Each one checks a statement in this order:

| Step | Rule | Refusal |
|---|---|---|
| 1. Read guard | always on, whatever `allow_external` says: SQL through `check_sql`, KQL (Azure Monitor) through `check_kql` | `ReadOnlyViolation` (a `PermissionError`); the reason never quotes the statement |
| 2. `allow_external` | false (the default): the connector sends no query; it imports no client library, reads no environment variable, resolves no credential, builds no client and starts no process | `ExternalCallsDisabled` (a `PermissionError`) naming the setting; `health()` is `unavailable` with the same reason |
| 3. Send | `allow_external` true: the read statement is sent | the platform's own answer |

The emulator never leaves the machine (it ignores `allow_external`) and still applies step 1.
`allow_external` true opens reads, never writes: a write is refused at step 1 the same way
with the setting true or false.

### The SQL read guard (`adra.connectors.readonly.check_sql`)

- **One statement.** `--` and `/* */` comments outside string literals and one trailing `;`
  are set aside; anything after a `;`, a second `;` included, is refused. An empty or
  comment-only statement is refused.
- **A read first keyword.** The first keyword (after any opening parentheses) is `SELECT`,
  `WITH`, `SHOW`, `DESCRIBE`, `DESC`, `EXPLAIN`, `VALUES` or `TABLE`.
- **No write or control keyword as a token** outside string literals and quoted identifiers:
  `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `REPLACE`,
  `GRANT`, `REVOKE`, `OPTIMIZE`, `VACUUM`, `SET`, `RESET`, `USE`, `CALL`, `COPY`, `REFRESH`,
  `MSCK`, `CACHE`, `UNCACHE`, `RESTORE`, `CLONE`, `ANALYZE`, `REPAIR`, `LOAD`, `INTO`, and
  the former probe words `ATTACH`, `DETACH`, `PRAGMA`, `EXEC`, `EXECUTE`
  (`SQL_REFUSED_KEYWORDS`). So `WITH x AS (...) INSERT ...`, `SELECT ... INTO`,
  `EXPLAIN ANALYZE` and `SELECT ... FOR UPDATE` are refused. A keyword inside a literal
  (`'DROP TABLE t'`), inside a longer identifier (`updated_at`, `inserts`) or as a quoted
  identifier (`` `update` ``, `"delete"`) is data and stays allowed. Matching ignores case and
  folds compatibility characters (a full-width keyword is still the keyword).
- **Literals.** Single and double quotes delimit literals with doubled-quote escapes; backticks
  delimit quoted identifiers. The dialects disagree on backslash escapes and on dollar quoting
  (`$$...$$`), so the statement is read every way and allowed only when every reading allows
  it: a statement whose meaning depends on the dialect is refused (`'a\'` with a statement
  after it, for example).
- **Comments.** A line comment ends at any line break (a carriage return included); a nested,
  unterminated or executable (`/*!`) block comment is refused.
- **Consequence.** A column whose name is a refused keyword must be quoted
  (`` `load` ``), and the string function `replace()` is refused as the keyword `REPLACE`
  (`regexp_replace` and `translate` are read alternatives).

### The KQL read guard (`adra.connectors.readonly.check_kql`)

- One query: no `;`-separated statements (one trailing `;` is allowed), so a `let x = ...;`
  prefix is refused.
- No control command: a query that starts with `.` (after comments and blanks), a `.name`
  token after a pipe or a blank, and `.set`, `.append`, `.drop`, `.create`, `.alter` or
  `.ingest` anywhere outside string literals (`KQL_REFUSED_COMMANDS`) are refused.
- No `evaluate` of a plugin that runs code or calls another service (`KQL_REFUSED_PLUGINS`:
  `python`, `r`, `sql_request`, `http_request`, `http_request_post` and the other request
  plugins), hints such as `hint.distribution = ...` included.
- Literals: `'...'` and `"..."` with backslash escapes, verbatim `@'...'` and `@"..."`, and
  multi-line literals between triple backticks; `//` starts a comment.

### `allow_write`

Every data connector takes a keyword-only `allow_write` argument, false by default. Only a
caller that passes `allow_write=True` in code lifts the read guard; no ADRA code path passes it,
and a binding, a tool, the experiment skill and the environment never set it (there is no
setting or variable for it). With `allow_external` false a connector still sends nothing. The
emulator's seeded warehouse stays query-only even past the guard.

## The LLM cannot overturn the floor

Read-only-by-default is reinforced by deterministic-first (ADR-0001): the tools run first and a
blocking finding **stands regardless of the model's opinion**. The critic's first pass is
deterministic and non-overridable (`critic.deterministic_attacks`), and `pr_eval` forces
`changes-requested` whenever any grounding tool reports a blocker. So even a compromised or
hallucinating model cannot turn a real blocker into an approval.

## Why dry-run by default (ToolEmu)

High-impact agent actions must be gated (ToolEmu, Ruan 2023, `arXiv:2309.15817`): an agent reading
untrusted content with standing write capability is the classic agentic-risk shape. ADRA inverts
it: **read by default, act only on an explicit, confirmed opt-in**, so the dangerous capability is
never the default.

## What this IS and is NOT

- **IS** a read-first engine: analysis and verdicts with zero side effects until you opt in.
- **IS NOT** an agent with ambient write access. `--external` is a deliberate, per-invocation
  choice, and writes need a further human confirmation (next page).
- **IS NOT** a replacement for a read-only grant: the data connectors' read guard is the second
  line of defence behind a SELECT-only (or reader-role) identity at the platform.

## See also

- [02_gated-writes.md](./02_gated-writes.md) · the write gates in detail.
- [../methodologies/04_deterministic-first.md](../methodologies/04_deterministic-first.md) · why the
  floor, not the model, carries the verdict.
- [../guides/02_the-cli.md](../guides/02_the-cli.md) · `--external`.
