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
- **No side-effecting call.** A call (a name followed by `(`, blanks and comments allowed
  between them) of `http_request`, `secret`, `try_secret`, `list_secrets`, `reflect`,
  `try_reflect`, `java_method`, `read_files`, `cloud_files_state` (Auto Loader checkpoint
  metadata read by storage path, the same family as `read_files`), `remote_query` (a query run
  on another database) or `load_extension` (SQLite), or of any `ai_*` or `read_*` function
  (`SQL_REFUSED_FUNCTIONS`, `SQL_REFUSED_FUNCTION_PREFIXES`), is refused in any case and in a
  qualified name (`system.builtin.http_request(...)`). So is a call of a quoted or computed
  name (`` `http_request`(...) ``, `"load_extension"(...)`, `[name](...)`,
  `IDENTIFIER('x')(...)`) and a `USING` followed by a literal, written plain or with a prefix
  such as the raw `r'...'` or `R"..."` (the script transform `TRANSFORM (...) USING 'cmd'`).
  A column with one of these names (no `(` after it) stays allowed, and so does a quoted
  alias or CTE name with a column list (`` AS `my v`(a, b) ``, `` WITH `cte one`(a) AS (...) ``).
  `vector_search(...)` stays allowed: it reads a Unity Catalog vector index the identity is
  granted, inside the workspace, the same as reading a table.
  The lists are deny-lists: a function they do not name and that reaches another service
  passes the guard, which is one more reason the read-only grant stays the boundary.
- **No control character.** A control character other than tab, LF and CR (U+0000 to
  U+0008, U+000B, U+000C, U+000E to U+001F, U+007F) or the line separators U+0085, U+2028
  and U+2029 is refused anywhere in the statement, literals and comments included: the
  engines disagree on whether those end a comment.
- **Literals.** Single and double quotes delimit literals with doubled-quote escapes; backticks
  delimit quoted identifiers. The engines lex some text differently (backslash escapes in
  Spark, dollar quoting, `[name]` identifiers in SQLite), so the statement is read in each of
  those ways and allowed only when every reading allows it (`'a\'` with a statement after
  it, or `[a'b]` around a write, is refused).
- **Comments and hints.** A `--` comment ends at a carriage return or a line feed, and a
  backslash right before a line feed continues it onto the next line (Spark's lexer). SQLite
  ends a `--` comment only at a line feed, so a statement with a lone carriage return or a
  backslash-newline is also read that way. A nested, unterminated or executable (`/*!`)
  block comment is refused, and so is every optimizer hint (`/*+ ... */`), which Spark lexes
  as code rather than as a comment.
- **Consequence.** A column whose name is a refused keyword must be quoted
  (`` `load` ``), the string function `replace()` is refused as the keyword `REPLACE`
  (`regexp_replace` and `translate` are read alternatives), and a query that needs a hint
  runs without it.
- **Limits.** The guard models the lexers of Databricks SQL (Spark) and SQLite, including
  where each ends a comment; it is not a parser, and the read-only grant stays the boundary.

### The KQL read guard (`adra.connectors.readonly.check_kql`)

- One query: no `;`-separated statements (one trailing `;` is allowed), so a `let x = ...;`
  prefix is refused.
- No control command: a query that starts with `.` (after comments and blanks), a `.name`
  token after a pipe or a blank, and `.set`, `.append`, `.drop`, `.create`, `.alter` or
  `.ingest` anywhere outside string literals (`KQL_REFUSED_COMMANDS`) are refused.
- No `evaluate` of a plugin that runs code or calls another service (`KQL_REFUSED_PLUGINS`:
  `python`, `r`, `sql_request`, `http_request`, `http_request_post` and the other request
  plugins, and `infer_storage_schema` and `infer_storage_schema_with_suggestions`, which read
  a storage container named in the query; `KQL_REFUSED_PLUGIN_PREFIXES`: every `ai_*` plugin
  such as `ai_embeddings` or
  `ai_chat_completion`), hints such as `hint.distribution = ...` included. A hint whose value
  the guard cannot read (a bracketed name, a signed number) hides which plugin runs, so the
  `evaluate` is refused.
- No outbound or cross-resource read: the `externaldata` operator (`KQL_REFUSED_OPERATORS`,
  `external_data` too, a name followed by `(` or `[`) and a call of `adx()`, `cluster()`,
  `database()`, `workspace()`, `app()`, `resource()`, `external_table()` or `arg()` (Azure
  Resource Graph) (`KQL_REFUSED_FUNCTIONS`) are refused: a binding is approved for one
  resource only. A column with one of these names (`ExternalData`, `database`) stays allowed.
- No control character other than tab, LF and CR, and no U+0085, U+2028 or U+2029, anywhere
  in the query (the same rule as SQL). A lone carriage return (a CR not followed by a LF) is
  refused anywhere too, literals and comments included, so the guard and the engine never
  disagree on where a `//` comment ends.
- Literals: `'...'` and `"..."` with backslash escapes, verbatim `@'...'` and `@"..."`, and
  multi-line literals between triple backticks; a `//` comment ends at a line feed (a CRLF
  included). A `~~~` outside a literal is refused, whether or not the engine reads it as a
  delimiter.
- The scan is linear in the length of the query, hint chains included.

Both checks take time linear in the length of the text. SQL is lexed once per reading in
place (only comments and literals are matched, plain text is copied as it is), a skeleton
that several readings share is checked once, and each distinct word is classified once per
statement. The tests bound the check of a 1 MiB statement that needs all 16 readings at 5
seconds, in each of eight shapes (nested calls, many short or non-ASCII words, quoted aliases
and CTE names with column lists, repeated `JOIN ... USING`, literals and comments).

### `allow_write`

Every data connector takes a keyword-only `allow_write` argument, false by default. Only a
caller that passes `allow_write=True` in code lifts the read guard; no ADRA code path passes it,
and a binding, a tool, the experiment skill and the environment never set it (there is no
setting or variable for it). With `allow_external` false a connector still sends nothing. The
emulator's seeded warehouse stays query-only even past the guard.

`allow_external` and `allow_write` must be bools: a constructor or `get_data_provider`
raises `ValueError` for anything else, so a binding's string `"false"` never opens a
connector. `allow_write` is a read-only property set once at construction, and the guard
applies the connector class's fixed dialect (`dialect` is read-only too), so changing an
attribute after construction never lifts or switches the guard.

### The `adra-applied` skill scripts

`skills/adra-applied/scripts/sql_probe.py` and `preflight.py` send SQL to a warehouse through
the `databricks` CLI. They are standard library only, so the guard is vendored as
`scripts/_readonly.py`, a byte-equal copy of `adra/connectors/readonly.py` (a test keeps them
equal). `sql_probe.py` refuses a statement the guard refuses before any command, fixture or
dry-run; `preflight.py` accepts `--catalog` and `--schema` only as identifiers and `--group`
only as a plain principal name, renders them quoted, and passes every statement it builds
through the guard before sending it.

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
