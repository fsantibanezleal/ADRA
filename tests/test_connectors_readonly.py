"""Issue 54: the read guard of every data connector (``adra.connectors.readonly``).

One pure function per query dialect: ``check_sql(text)`` and ``check_kql(text)`` return
``None`` for one allowed read statement or the reason for a refusal. A refusal never quotes
the statement. Every edge case of the issue is one parametrized case below: casing,
comments in every position, write keywords inside string literals, identifiers and quoted
identifiers, a write after ``WITH``, several statements, empty and comment-only text, a
non-breaking space and a statement of 1 MB under a time bound.
"""

from __future__ import annotations

import re
import time

import pytest

from adra.connectors.readonly import (
    KQL_REFUSED_COMMANDS,
    KQL_REFUSED_PLUGINS,
    SQL_READ_KEYWORDS,
    SQL_REFUSED_KEYWORDS,
    ExternalCallsDisabled,
    ReadOnlyViolation,
    check,
    check_kql,
    check_sql,
    dialect_of,
    guard,
)

NBSP = "\u00a0"
MARKER = "zq_marker_tbl_7f3"

# --- SQL ---------------------------------------------------------------------------------

SQL_ALLOWED = [
    ("select", "SELECT a FROM t"),
    ("lower case", "select a from t where b = 1"),
    ("mixed case", "SeLeCt a FrOm t"),
    ("with", "WITH x AS (SELECT 1 AS a) SELECT a FROM x"),
    ("with lower case", "with x as (select 1 as a) select a from x"),
    ("show", "SHOW TABLES IN main.default"),
    ("describe", "DESCRIBE TABLE EXTENDED main.default.t"),
    ("desc", "DESC t"),
    ("explain", "EXPLAIN SELECT 1"),
    ("values", "VALUES (1), (2)"),
    ("table", "TABLE main.default.t"),
    ("parenthesized query", "(SELECT 1)"),
    ("order by desc", "SELECT a FROM t ORDER BY a DESC"),
    ("trailing semicolon", "SELECT 1;"),
    ("trailing semicolon and spaces", "SELECT 1 ;  \n"),
    ("trailing semicolon then comment", "SELECT 1; -- done"),
    ("trailing semicolon then block comment", "SELECT 1; /* done */"),
    ("leading line comment", "-- probe p01\nSELECT 1"),
    ("leading block comment", "/* probe p01 */ SELECT 1"),
    ("comments between tokens", "SELECT /* c1 */ a -- c2\n FROM /* c3 */ t"),
    ("comment at the end", "SELECT 1 /* end */"),
    ("line comment at the end without newline", "SELECT 1 -- end"),
    ("line comment holding a write", "SELECT 1 -- DROP TABLE t; DELETE FROM t"),
    ("block comment holding a write", "SELECT /* DELETE FROM t; */ 1"),
    ("write keyword in a single-quoted literal",
     "SELECT * FROM t WHERE note = 'DROP TABLE t; DELETE FROM t'"),
    ("write keyword in a double-quoted literal", 'SELECT "insert into x" AS s'),
    ("doubled quote escape", "SELECT 'it''s; DROP TABLE t' AS s"),
    ("escaped backslash", "SELECT 'a\\\\b' AS s"),
    ("semicolon in a literal", "SELECT ';' AS s"),
    ("comment markers in literals", "SELECT '--' AS a, '/*' AS b, \"*/\" AS c FROM t"),
    ("write keyword inside identifiers",
     "SELECT updated_at, inserts, deleted, created_by, settings, reuse, intox FROM t"),
    ("keyword as a backtick quoted identifier", "SELECT `update`, `drop`, `set` FROM t"),
    ("keyword as a double-quoted identifier", 'SELECT "delete", "into" FROM "insert"'),
    ("doubled backtick in a quoted identifier", "SELECT `a``drop` FROM t"),
    ("non-breaking space as separator", f"SELECT{NBSP}a{NBSP}FROM{NBSP}t"),
    ("non-breaking space after the trailing semicolon", f"SELECT 1;{NBSP}"),
    ("dollar sign inside a literal", "SELECT '${var}' AS v, '$$' AS w"),
    ("dollar-quoted read", "SELECT $$ plain text $$ AS v"),
    ("tabs and newlines", "\n\tSELECT\n\ta\n\tFROM\tt\n"),
]

SQL_REFUSED = [
    ("empty", ""),
    ("whitespace only", "   \n\t  "),
    ("non-breaking spaces only", NBSP * 3),
    ("only a line comment", "-- nothing here"),
    ("only a block comment", "/* nothing here */"),
    ("only comments", "-- a\n/* b */ -- c\n"),
    ("only a semicolon", ";"),
    ("insert", "INSERT INTO t VALUES (1)"),
    ("insert lower case", "insert into t values (1)"),
    ("delete mixed case", "DeLeTe FROM t"),
    ("update", "UPDATE t SET a = 1"),
    ("merge", "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE"),
    ("create", "CREATE TABLE t (a INT)"),
    ("create or replace", "CREATE OR REPLACE TABLE t AS SELECT 1"),
    ("alter", "ALTER TABLE t ADD COLUMN b INT"),
    ("drop", "DROP TABLE t"),
    ("truncate", "TRUNCATE TABLE t"),
    ("replace into", "REPLACE INTO t VALUES (1)"),
    ("grant", "GRANT SELECT ON TABLE t TO someone"),
    ("revoke", "REVOKE SELECT ON TABLE t FROM someone"),
    ("optimize", "OPTIMIZE t ZORDER BY (a)"),
    ("vacuum", "VACUUM t RETAIN 0 HOURS"),
    ("set", "SET spark.sql.ansi.enabled = true"),
    ("reset", "RESET"),
    ("use", "USE CATALOG main"),
    ("call", "CALL do_something()"),
    ("copy", "COPY INTO t FROM '/Volumes/x' FILEFORMAT = CSV"),
    ("refresh", "REFRESH TABLE t"),
    ("msck", "MSCK REPAIR TABLE t"),
    ("cache", "CACHE TABLE t"),
    ("uncache", "UNCACHE TABLE t"),
    ("restore", "RESTORE TABLE t TO VERSION AS OF 1"),
    ("clone", "CREATE TABLE c SHALLOW CLONE t"),
    ("analyze", "ANALYZE TABLE t COMPUTE STATISTICS"),
    ("repair", "REPAIR TABLE t"),
    ("load", "LOAD DATA INPATH '/x' INTO TABLE t"),
    ("pragma", "PRAGMA writable_schema = 1"),
    ("attach", "ATTACH DATABASE 'x.db' AS y"),
    ("execute immediate", "EXECUTE IMMEDIATE 'DROP TABLE t'"),
    ("an unknown verb", "LIST '/Volumes/x'"),
    ("comment on", "COMMENT ON TABLE t IS 'x'"),
    ("a statement that starts with a literal", "'x'"),
    ("with then insert", "WITH x AS (SELECT 1 AS a) INSERT INTO t SELECT a FROM x"),
    ("with then insert lower case", "with x as (select 1) insert into t select * from x"),
    ("with then delete", "WITH x AS (SELECT 1) DELETE FROM t"),
    ("select into", "SELECT a INTO new_t FROM t"),
    ("select for update", "SELECT a FROM t FOR UPDATE"),
    ("explain analyze", "EXPLAIN ANALYZE SELECT 1"),
    ("explain insert", "EXPLAIN INSERT INTO t VALUES (1)"),
    ("two statements", "SELECT 1; DROP TABLE t"),
    ("two reads", "SELECT 1; SELECT 2"),
    ("two semicolons", "SELECT 1;;"),
    ("a statement after a trailing comment", "SELECT 1; /* x */ DELETE FROM t"),
    ("line comment before the verb", "-- harmless\nDROP TABLE t"),
    ("block comment before the verb", "/* harmless */ DELETE FROM t"),
    ("comment before a second statement", "SELECT 1 /* c */ ; DROP TABLE t"),
    ("a newline ends a line comment", "SELECT 1 -- c\n; DROP TABLE t"),
    ("a carriage return ends a line comment", "SELECT 1 -- c\rDROP TABLE t"),
    ("a line separator ends a line comment", "SELECT 1 -- c\u2028DROP TABLE t"),
    ("a nested block comment", "SELECT 1 /* a /* b */ DROP TABLE t */"),
    ("an unterminated block comment", "SELECT 1 /* never closed"),
    ("an executable comment", "SELECT 1 /*!50000 , (SELECT 2) */"),
    ("an unterminated string", "SELECT 'abc"),
    ("an unterminated quoted identifier", "SELECT `abc FROM t"),
    ("a backslash escape read two ways", "SELECT 'a\\' ; DROP TABLE t; --'"),
    ("a dollar quote read two ways", "SELECT $$ ' $$; DROP TABLE t; --'"),
    ("an unterminated dollar quote", "SELECT $tag$ abc"),
    ("a non-breaking space before a write", f"{NBSP}DELETE FROM t"),
    ("a non-breaking space between statements", f"SELECT 1;{NBSP}DROP TABLE t"),
    ("a full-width keyword", "SELECT 1 \uff24\uff32\uff2f\uff30"),
    ("a keyword after digits", "SELECT 1delete FROM t"),
]


@pytest.mark.parametrize(("case", "sql"), SQL_ALLOWED, ids=[c for c, _ in SQL_ALLOWED])
def test_sql_read_statements_are_allowed(case: str, sql: str) -> None:
    assert check_sql(sql) is None, case


@pytest.mark.parametrize(("case", "sql"), SQL_REFUSED, ids=[c for c, _ in SQL_REFUSED])
def test_sql_write_control_and_malformed_statements_are_refused(case: str, sql: str) -> None:
    reason = check_sql(sql)
    assert isinstance(reason, str) and reason, case
    assert len(reason) < 200
    if sql.strip():
        assert sql.strip() not in reason, "a refusal never quotes the statement"


@pytest.mark.parametrize("keyword", sorted(
    {"INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP", "TRUNCATE", "REPLACE",
     "GRANT", "REVOKE", "OPTIMIZE", "VACUUM", "SET", "RESET", "USE", "CALL", "COPY",
     "REFRESH", "MSCK", "CACHE", "UNCACHE", "RESTORE", "CLONE", "ANALYZE", "REPAIR", "LOAD",
     "INTO"}))
def test_every_listed_write_or_control_keyword_is_refused_anywhere(keyword: str) -> None:
    assert keyword in SQL_REFUSED_KEYWORDS
    for sql in (f"SELECT a FROM t WHERE {keyword} = 1", f"SELECT a FROM t {keyword.lower()}",
                f"WITH x AS (SELECT 1) {keyword.title()} x"):
        assert check_sql(sql) is not None, sql
    # inside a literal or a quoted identifier it is data
    assert check_sql(f"SELECT '{keyword}' AS a, `{keyword}` FROM t") is None


def test_the_former_probe_write_words_stay_refused() -> None:
    for word in ("ATTACH", "DETACH", "PRAGMA", "EXEC", "EXECUTE"):
        assert word in SQL_REFUSED_KEYWORDS
        assert check_sql(f"SELECT a FROM t {word}") is not None


def test_the_read_keywords_are_the_documented_ones() -> None:
    assert {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"} <= SQL_READ_KEYWORDS
    assert not SQL_READ_KEYWORDS & SQL_REFUSED_KEYWORDS


# --- KQL ---------------------------------------------------------------------------------

KQL_ALLOWED = [
    ("pipe chain read", ("AzureActivity | where TimeGenerated > ago(1d) | summarize n = count() "
                         "by OperationName | top 10 by n")),
    ("multi-line pipe chain", "AppTraces\n| where SeverityLevel >= 3\n| take 50\n"),
    ("string literal holding .drop", 'AppTraces | where Message has ".drop table T" | take 5'),
    ("single-quoted literal holding a control command",
     "AppTraces | where Message == '.set-or-append T <| print 1'"),
    ("escaped quote inside a literal", "print s = 'it\\'s .drop table T'"),
    ("verbatim literal ending in a backslash", "AppTraces | where Path == @'C:\\temp\\' | take 1"),
    ("multi-line literal", "print s = ```\n.drop table T\n```"),
    ("leading comment", "// probe p01\nAppTraces | take 5"),
    ("trailing comment", "AppTraces | take 5 // .drop table T"),
    ("member access", "AppTraces | extend p = todynamic(Properties).name | take 1"),
    ("number with a leading dot", "AppTraces | where Score > .5 | take 1"),
    ("a read plugin", "AppTraces | evaluate bag_unpack(Properties)"),
    ("a read plugin with a hint", ("AppTraces | evaluate hint.distribution = per_node "
                                   "autocluster()")),
    ("datatable", "datatable(a: int) [1, 2] | take 1"),
    ("trailing semicolon", "AppTraces | take 1;"),
    ("non-breaking space", f"AppTraces{NBSP}|{NBSP}take 1"),
    ("an identifier named r", "AppTraces | extend r = 1 | project r"),
]

KQL_REFUSED = [
    ("empty", ""),
    ("whitespace only", " \n\t "),
    ("only a comment", "// nothing here"),
    ("control command", ".drop table T"),
    ("control command upper case", ".DROP TABLE T"),
    ("a show command", ".show tables"),
    ("control command after a comment", "// harmless\n.drop table T"),
    ("control command after blank lines", "\n\n   .set-or-append T <| print 1"),
    ("control command after a pipe", "AppTraces | take 1 | .append T"),
    ("ingest anywhere", "print x = 1 | extend y = .ingest"),
    ("create as a member", "AppTraces | extend a = b.create"),
    ("alter as a member", "AppTraces | extend a = b.alter"),
    ("semicolon-separated queries", "AppTraces | take 1; AppTraces | take 2"),
    ("let statement", "let x = 1; print x"),
    ("control command after a semicolon", "print 1; .drop table T"),
    ("two semicolons", "print 1;;"),
    ("evaluate python", "AppTraces | evaluate python(typeof(*), 'result = df')"),
    ("evaluate r", "AppTraces | evaluate r(typeof(*), 'result <- df')"),
    ("evaluate python with a hint",
     "AppTraces | evaluate hint.distribution = per_node python(typeof(*), 'x')"),
    ("evaluate python in mixed case", "AppTraces | EVALUATE Python(typeof(*), 'x')"),
    ("evaluate an outbound request", "print 1 | evaluate http_request_post('https://x', '', '')"),
    ("evaluate a sql request", "evaluate sql_request('Server=x', 'DELETE FROM t')"),
    ("evaluate without a plugin", "AppTraces | evaluate"),
    ("an unterminated literal", "AppTraces | where a == 'x"),
    ("an unterminated multi-line literal", "print s = ```abc"),
    ("a verbatim literal does not escape its quote", "print @'a\\' ; .drop table T'"),
]


@pytest.mark.parametrize(("case", "kql"), KQL_ALLOWED, ids=[c for c, _ in KQL_ALLOWED])
def test_kql_read_queries_are_allowed(case: str, kql: str) -> None:
    assert check_kql(kql) is None, case


@pytest.mark.parametrize(("case", "kql"), KQL_REFUSED, ids=[c for c, _ in KQL_REFUSED])
def test_kql_control_commands_writes_and_malformed_queries_are_refused(case: str,
                                                                      kql: str) -> None:
    reason = check_kql(kql)
    assert isinstance(reason, str) and reason, case
    assert len(reason) < 200
    if kql.strip():
        assert kql.strip() not in reason, "a refusal never quotes the query"


def test_the_kql_refused_names_are_the_documented_ones() -> None:
    assert {"set", "append", "drop", "create", "alter", "ingest"} <= KQL_REFUSED_COMMANDS
    assert {"python", "r"} <= KQL_REFUSED_PLUGINS


# --- refusals never quote the statement --------------------------------------------------

MARKED_SQL = [
    f"DROP TABLE {MARKER}",
    f"SELECT * FROM {MARKER}; DELETE FROM x",
    f"WITH {MARKER} AS (SELECT 1) INSERT INTO t SELECT 1",
    f"SELECT '{MARKER}",
    f"/* {MARKER} */",
    f"{MARKER} SELECT",
    f"SELECT {MARKER} INTO t2 FROM t",
    f"SELECT 1 /* {MARKER}",
]
MARKED_KQL = [
    f".drop table {MARKER}",
    f"{MARKER} | take 1; .drop table x",
    f"{MARKER} | evaluate python(typeof(*), 'x')",
    f"// {MARKER}",
    f"print '{MARKER}",
]


@pytest.mark.parametrize("sql", MARKED_SQL)
def test_a_sql_refusal_names_no_part_of_the_statement(sql: str) -> None:
    reason = check_sql(sql)
    assert reason is not None and MARKER not in reason
    with pytest.raises(ReadOnlyViolation) as caught:
        guard(sql, "sql")
    assert MARKER not in str(caught.value)


@pytest.mark.parametrize("kql", MARKED_KQL)
def test_a_kql_refusal_names_no_part_of_the_query(kql: str) -> None:
    reason = check_kql(kql)
    assert reason is not None and MARKER not in reason
    with pytest.raises(ReadOnlyViolation) as caught:
        guard(kql, "kql")
    assert MARKER not in str(caught.value)


# --- a very long statement under a time bound --------------------------------------------

_ONE_MB = 1024 * 1024


def _long_read() -> str:
    # backslashes and dollar signs inside literals; the shapes that force every lexing
    # reading are timed by the 1 MiB test further down
    parts, size, i = [], 0, 0
    while size < _ONE_MB:
        part = f"'v{i}\\\\$' AS c{i}"
        parts.append(part)
        size += len(part) + 2
        i += 1
    return "SELECT " + ", ".join(parts) + " FROM t"


@pytest.mark.parametrize("variant", ["read", "write at the end", "second statement at the end"])
def test_a_one_megabyte_statement_is_checked_within_the_time_bound(variant: str) -> None:
    sql = _long_read()
    if variant == "write at the end":
        sql += " WHERE a IN (SELECT 1) FOR UPDATE"
    elif variant == "second statement at the end":
        sql += "; DROP TABLE t"
    assert len(sql) >= _ONE_MB
    started = time.perf_counter()
    reason = check_sql(sql)
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0, f"check_sql took {elapsed:.2f}s on {len(sql)} characters"
    assert (reason is None) == (variant == "read")


def test_a_one_megabyte_kql_query_is_checked_within_the_time_bound() -> None:
    body = "AppTraces | where " + " or ".join(f"Message has 'v{i}\\\\'" for i in range(60000))
    assert len(body) >= _ONE_MB
    started = time.perf_counter()
    assert check_kql(body) is None
    assert check_kql(body + " | .drop table T") is not None
    assert time.perf_counter() - started < 5.0


# --- dispatch ----------------------------------------------------------------------------


def test_check_dispatches_by_dialect_and_refuses_an_unknown_dialect() -> None:
    assert check("SELECT 1", "sql") is None
    assert check("AppTraces | take 1", "kql") is None
    assert check(".drop table T", "kql") is not None
    with pytest.raises(ValueError):
        check("SELECT 1", "cypher")


def test_guard_raises_a_permission_error_and_allow_write_lifts_it() -> None:
    with pytest.raises(ReadOnlyViolation) as caught:
        guard("DELETE FROM t", "sql")
    assert isinstance(caught.value, PermissionError)
    assert caught.value.dialect == "sql" and caught.value.reason
    guard("SELECT 1", "sql")
    guard("DELETE FROM t", "sql", allow_write=True)  # only a caller in code passes it


def test_external_calls_disabled_names_the_setting() -> None:
    exc = ExternalCallsDisabled("databricks")
    assert isinstance(exc, PermissionError) and "allow_external" in str(exc)
    assert exc.connector == "databricks"


# --- review of 2026-12-21: hints, side-effecting calls, brackets, KQL outbound reads ------

# Each input of the review's reproductions, verbatim (F1, F2, F4), plus the variants.
REVIEW_SQL_REFUSED = [
    # F1: an optimizer hint is lexed as code by Spark, so the guard refuses every /*+
    ("hint hides a CTE insert",
     "WITH x AS (SELECT /*+ FOO('*/') */ 1 AS a) INSERT INTO t SELECT a FROM x -- '"),
    ("hint with a backtick hides a CTE insert",
     "WITH x AS (SELECT /*+ FOO(`*/`) */ 1 AS a) INSERT INTO t SELECT a FROM x -- `"),
    ("hint hides a merge delete",
     ("WITH s AS (SELECT /*+ FOO('*/') */ 1 AS id) MERGE INTO t USING s ON t.id = s.id "
      "WHEN MATCHED THEN DELETE -- '")),
    ("hint hides a second statement", "SELECT /*+ FOO('*/') */ 1; DROP TABLE t -- '"),
    ("statement inside a hint", "SELECT /*+ ; DROP TABLE t; */ 1"),
    ("explain of a hint-hidden insert",
     "EXPLAIN WITH x AS (SELECT /*+ FOO('*/') */ 1 AS a) INSERT INTO t SELECT a FROM x -- '"),
    ("an ordinary hint", "SELECT /*+ BROADCAST(u) */ * FROM t JOIN u ON t.id = u.id"),
    # F2: calls of side-effecting functions, and of quoted or computed names
    ("http_request", ("SELECT http_request(conn => 'c', method => 'POST', path => '/x', "
                      "json => to_json(named_struct('a', 1)))")),
    ("ai_query", "SELECT ai_query('endpoint', 'prompt')"),
    ("reflect", "SELECT reflect('java.lang.System', 'exit', 0)"),
    ("java_method", "SELECT java_method('java.lang.Thread', 'sleep', 100000L)"),
    ("load_extension", "SELECT load_extension('evil')"),
    ("secret", "SELECT secret('scope', 'key')"),
    ("backtick-quoted http_request",
     "SELECT `http_request`(conn => 'c', method => 'POST', path => '/x')"),
    ("try_secret", "SELECT try_secret('scope', 'key')"),
    ("try_reflect", "SELECT try_reflect('java.lang.Thread', 'sleep', 1L)"),
    ("read_files", "SELECT * FROM read_files('/Volumes/x/y', format => 'csv')"),
    ("another read_ source", "SELECT * FROM read_kafka(bootstrapServers => 'h:9092')"),
    ("another ai_ function", "SELECT ai_gen('prompt') AS g"),
    ("upper case and a blank before the parenthesis", "SELECT HTTP_REQUEST (conn => 'c')"),
    ("a comment before the parenthesis", "SELECT secret/* c */('scope', 'key')"),
    ("a qualified name", "SELECT system.builtin.http_request(conn => 'c')"),
    ("a full-width name", "SELECT \uff53ecret('scope', 'key')"),
    ("a double-quoted name", 'SELECT "load_extension"(\'evil\')'),
    ("a quoted qualified name", "SELECT `system`.`builtin`.`reflect`('a', 'b')"),
    ("a computed name", "SELECT IDENTIFIER('http_request')(conn => 'c')"),
    ("a script transform", "SELECT TRANSFORM(a, b) USING 'cat' AS (c, d) FROM t"),
    # F4: SQLite [identifier] quoting
    ("bracket identifiers hide a CTE delete",
     "WITH x AS (SELECT 1 AS [a'b]) DELETE FROM t WHERE EXISTS (SELECT 1 AS [c'd])"),
    ("bracket identifiers hide a second statement",
     "SELECT [a'b] FROM t; DROP TABLE t; SELECT [c'd]"),
    ("a bracket-quoted name", "SELECT [load_extension]('evil')"),
    ("an unterminated bracket", "SELECT [a FROM t"),
]

REVIEW_SQL_ALLOWED = [
    ("columns named like the refused functions",
     "SELECT secret, reflect, http_request, java_method, read_files, ai_query FROM t"),
    ("columns that start like them", ("SELECT secret_id, ai_score, http_request_id, "
                                      "read_files_count FROM t")),
    ("a qualified column", "SELECT t.secret FROM t"),
    ("a refused name inside a literal", "SELECT 'http_request(x)' AS s, `ai_query` AS q FROM t"),
    ("join using", "SELECT * FROM t JOIN u USING (id)"),
    ("a lambda", "SELECT transform(arr, x -> x + 1) FROM t"),
    ("an array index", "SELECT arr[0], arr[1] FROM t"),
    ("a map key", "SELECT m['key'] FROM t"),
    ("an ordinary comment", "SELECT /* note */ 1"),
    ("an identifier from a string", "SELECT * FROM IDENTIFIER('main.default.t')"),
    ("parenthesized conditions", "SELECT * FROM t WHERE (a = 1) AND (b = 2)"),
    ("a union of parenthesized queries", "(SELECT 1) UNION (SELECT 2)"),
]


@pytest.mark.parametrize(("case", "sql"), REVIEW_SQL_REFUSED,
                         ids=[c for c, _ in REVIEW_SQL_REFUSED])
def test_the_review_sql_reproductions_are_refused(case: str, sql: str) -> None:
    reason = check_sql(sql)
    assert isinstance(reason, str) and reason, case
    assert sql.strip() not in reason


@pytest.mark.parametrize(("case", "sql"), REVIEW_SQL_ALLOWED,
                         ids=[c for c, _ in REVIEW_SQL_ALLOWED])
def test_ordinary_reads_near_the_new_rules_stay_allowed(case: str, sql: str) -> None:
    assert check_sql(sql) is None, case


def test_the_refused_sql_functions_are_the_documented_ones() -> None:
    from adra.connectors.readonly import SQL_REFUSED_FUNCTION_PREFIXES, SQL_REFUSED_FUNCTIONS

    assert {"HTTP_REQUEST", "SECRET", "TRY_SECRET", "REFLECT", "TRY_REFLECT", "JAVA_METHOD",
            "READ_FILES", "LOAD_EXTENSION"} <= SQL_REFUSED_FUNCTIONS
    assert {"AI_", "READ_"} <= set(SQL_REFUSED_FUNCTION_PREFIXES)
    for name in sorted(SQL_REFUSED_FUNCTIONS):
        assert check_sql(f"SELECT {name.lower()}(1)") is not None, name
        assert check_sql(f"SELECT {name.lower()} FROM t") is None, name


REVIEW_KQL_REFUSED = [
    # F5: ai_ plugins, externaldata and the cross-resource functions
    ("ai_embeddings", "T | evaluate ai_embeddings(typeof(*), 'x')"),
    ("ai_chat_completion", "T | evaluate ai_chat_completion(typeof(*), 'x')"),
    ("ai_chat_completion_prompt", "T | evaluate ai_chat_completion_prompt(typeof(*), 'x')"),
    ("ai_embed_text", "T | evaluate ai_embed_text('x', 'y')"),
    ("an ai_ plugin after a hint",
     "T | evaluate hint.distribution = per_node ai_embeddings(typeof(*), 'x')"),
    ("an ai_ plugin after a comment", "T | evaluate // c\n ai_embeddings(typeof(*), 'x')"),
    ("externaldata",
     "externaldata (a:string) [@'https://example.invalid/x.csv'] with (format='csv')"),
    ("external_data", "external_data (a:string) [@'https://example.invalid/x.csv']"),
    ("adx", "adx('https://example.invalid/db').T | take 1"),
    ("cluster and database", "cluster('c').database('d').T | take 1"),
    ("database", "database('d').T | take 1"),
    ("workspace", "union workspace('w').AppTraces, AppTraces | take 1"),
    ("app", "app('a').requests | take 1"),
    ("resource", "resource('/subscriptions/x').AzureActivity | take 1"),
    ("external_table", "external_table('x') | take 1"),
    # F6: a ~~~ delimiter outside literals
    ("~~~ hides an evaluate python",
     "print s = ~~~'~~~ | evaluate python(typeof(*), ~~~result=df~~~) | extend t = ~~~'~~~"),
    ("~~~ hides a control command", "print s = ~~~'~~~; .drop table T; print t = ~~~'~~~"),
    ("a plain ~~~ literal", "print s = ~~~x~~~"),
]

REVIEW_KQL_ALLOWED = [
    ("~~~ inside a literal", "T | where Msg has '~~~' | take 1"),
    ("columns named like the functions", "T | project app, workspace, cluster_name, database"),
    ("a comparison on a column named database", "T | where database == 'x' | take 1"),
    ("a column that starts with ai_", "T | extend ai_score = 1 | take 1"),
    ("a column that holds externaldata in its name", "T | project externaldata_col"),
]


@pytest.mark.parametrize(("case", "kql"), REVIEW_KQL_REFUSED,
                         ids=[c for c, _ in REVIEW_KQL_REFUSED])
def test_the_review_kql_reproductions_are_refused(case: str, kql: str) -> None:
    reason = check_kql(kql)
    assert isinstance(reason, str) and reason, case
    assert kql.strip() not in reason


@pytest.mark.parametrize(("case", "kql"), REVIEW_KQL_ALLOWED,
                         ids=[c for c, _ in REVIEW_KQL_ALLOWED])
def test_ordinary_kql_near_the_new_rules_stays_allowed(case: str, kql: str) -> None:
    assert check_kql(kql) is None, case


def test_the_refused_kql_names_are_documented_constants() -> None:
    from adra.connectors.readonly import (
        KQL_REFUSED_FUNCTIONS,
        KQL_REFUSED_OPERATORS,
        KQL_REFUSED_PLUGIN_PREFIXES,
    )

    assert {"adx", "cluster", "database", "workspace", "app"} <= KQL_REFUSED_FUNCTIONS
    assert {"externaldata", "external_data"} <= KQL_REFUSED_OPERATORS
    assert "ai_" in KQL_REFUSED_PLUGIN_PREFIXES


@pytest.mark.parametrize("text", [f"SELECT ai_{MARKER}(1)", f"SELECT read_{MARKER}('x')",
                                  f"SELECT `{MARKER}`(1)"])
def test_a_refused_call_names_no_part_of_the_statement(text: str) -> None:
    reason = check_sql(text)
    assert reason is not None and MARKER not in reason


def test_a_refused_ai_plugin_names_no_part_of_the_query() -> None:
    reason = check_kql(f"T | evaluate ai_{MARKER}(typeof(*), 'x')")
    assert reason is not None and MARKER not in reason


# F9: check_kql is linear (no copy of the rest of the text per evaluate).
@pytest.mark.parametrize("variant", ["many evaluates", "a long hint chain"])
def test_kql_evaluate_scan_is_linear(variant: str) -> None:
    if variant == "many evaluates":
        kql = "T | " + "evaluate a " * 95000          # the review's 1 MB input
        assert len(kql) >= 950_000
    else:
        # every evaluate in the chain is a hint value; each one ends at the same plugin
        kql = "T | evaluate " + "hint.a = evaluate " * 5000 + "autocluster()"
    started = time.perf_counter()
    reason = check_kql(kql)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, f"check_kql took {elapsed:.2f}s on {len(kql)} characters"
    assert reason is None
    refused = kql.replace("autocluster()", "python(typeof(*), 'x')") \
        if variant == "a long hint chain" else kql + "| evaluate python(typeof(*), 'x')"
    assert check_kql(refused) is not None


def test_the_docs_describe_the_guard_as_built() -> None:
    from _helpers import REPO_ROOT

    def read(rel: str) -> str:
        return (REPO_ROOT / rel).read_text(encoding="utf-8")

    module = read("adra/connectors/readonly.py")
    assert "a statement whose meaning depends on\nthe dialect is refused" not in module
    usage = read("docs/frameworks/03_databricks-sdk/01_usage-and-safety.md")
    assert "_FORBIDDEN_PREFIXES" not in usage and "check_sql" in usage and "allow_write" in usage
    landing = read("docs/frameworks/03_databricks-sdk/03_databricks-sdk.md")
    assert "rejected in-loop unless `allow_external`" not in landing
    azure = read("docs/frameworks/04_azure-identity-monitor/01_usage-and-gotchas.md")
    assert "allow_external=False" in azure and "check_kql" in azure
    security = read("docs/security/security.md")
    assert "every tool & connector" not in security
    posture = read("docs/security/01_read-only-default.md")
    for needle in ("/*+", "http_request", "ai_", "read_", "load_extension", "[", "USING",
                   "externaldata", "cluster()", "~~~"):
        assert needle in posture, needle
    assert "a statement whose meaning depends on the dialect is refused" not in posture
    changelog = read("CHANGELOG.md").split("## [0.09.000]", 1)[1].split("\n## [", 1)[0]  # the release that built the guard
    for needle in ("/*+", "http_request", "externaldata", "~~~", "ValueError"):
        assert needle in changelog, needle


# --- re-review of 2026-12-21: comment ends, control characters, raw literals, hints --------

# The control characters and line separators refused anywhere in a statement or query.
CONTROL_CHARACTERS = ([chr(c) for c in range(0x09)] + ["\x0b", "\x0c"]
                      + [chr(c) for c in range(0x0e, 0x20)] + ["\x7f", "\x85", "\u2028",
                                                               "\u2029"])
_R1_BREAKS = ["\x0b", "\x0c", "\x85", "\u2028", "\u2029"]

RE_REVIEW_SQL_REFUSED = [
    # R1: a -- comment ends only at a CR or LF in Spark, and a backslash right before a LF
    # continues it; the guard ended it earlier, so a quote hid the write
    *[(f"comment ended by U+{ord(ch):04X} hides a CTE insert",
       f"WITH x AS (SELECT 1 AS a --c{ch}'\n) INSERT INTO t SELECT a FROM x --'")
      for ch in _R1_BREAKS],
    ("a backslash-newline continues the comment over a CTE insert",
     "WITH x AS (SELECT 1 AS a --c\\\n'\n) INSERT INTO t SELECT a FROM x --'"),
    ("a backslash-newline continues the comment over a merge delete",
     ("WITH s AS (SELECT 1 AS id --c\\\n'\n) MERGE INTO t USING s ON t.id = s.id "
      "WHEN MATCHED THEN DELETE --'")),
    ("a backslash-newline continues the comment over a second statement",
     "SELECT 1 --c\\\n'\n; DELETE FROM t --'"),
    ("explain of a comment-hidden insert",
     "EXPLAIN WITH x AS (SELECT 1 AS a --c\\\n'\n) INSERT INTO t SELECT a FROM x --'"),
    ("several backslashes before the newline still continue the comment",
     "SELECT 1 --c\\\\\\\n'\n; DELETE FROM t --'"),
    # SQLite ends a -- comment only at a LF: the same text read its way
    ("a lone carriage return read the SQLite way",
     "WITH x AS (SELECT 1 AS a --c\r'\n) DELETE FROM t WHERE a = 1 --'"),
    ("a backslash-newline read the SQLite way", "WITH x AS (SELECT 1 AS a) --c\\\nDELETE FROM t"),
    # R2: a script transform whose script is a raw or prefixed literal
    ("USING a raw literal", "SELECT TRANSFORM(a) USING r'cat' AS (b) FROM t"),
    ("USING an upper-case raw double-quoted literal",
     'SELECT TRANSFORM(a) USING R"cat" AS (b) FROM t'),
    ("USING a hex literal", "SELECT TRANSFORM(a) USING X'636174' AS (b) FROM t"),
    ("USING a literal right after a row format word",
     "SELECT TRANSFORM(a) ROW FORMAT DELIMITED USING'cat' AS (b) FROM t"),
    ("USING a raw literal after a comment", "SELECT TRANSFORM(a) USING /* c */ r'cat' FROM t"),
    # R4: calls that reach another database or list secrets
    ("remote_query",
     "SELECT * FROM remote_query('conn', database => 'db', query => 'DELETE FROM t RETURNING *')"),
    ("list_secrets", "SELECT * FROM list_secrets()"),
    ("remote_query in upper case", "SELECT * FROM REMOTE_QUERY ('conn', query => 'x')"),
]

RE_REVIEW_SQL_ALLOWED = [
    # R5: a quoted alias or CTE name with a column list is not a call
    ("a backticked alias with a column list", "SELECT * FROM VALUES (1, 2) AS `my v`(a, b)"),
    ("a backticked CTE name with a column list",
     "WITH `cte one`(a) AS (SELECT 1) SELECT * FROM `cte one`"),
    ("a second backticked CTE name with a column list",
     "WITH a AS (SELECT 1 AS x), `cte two`(b) AS (SELECT 2) SELECT * FROM a, `cte two`"),
    ("a backticked alias and column list in lower case",
     "select * from values (1) as `v one`(`a b`)"),
    # line endings and comments that every engine reads the same way
    ("CRLF line endings", "SELECT a -- note\r\nFROM t\r\n"),
    ("a comment that a backslash-newline continues",
     "SELECT 1 AS one -- c\\\n continued\nFROM t"),
    ("tabs", "SELECT\ta\tFROM\tt"),
    # names near the new rules
    ("columns named like the new functions", "SELECT remote_query, list_secrets FROM t"),
    ("a raw literal outside a transform", "SELECT r'C:\\temp' AS p"),
    ("join using a column list", "SELECT * FROM a JOIN b USING (id)"),
    ("join using two columns", "SELECT * FROM a LEFT JOIN b USING(id, day)"),
    ("using inside a literal", "SELECT 'USING ''cat''' AS u"),
]


@pytest.mark.parametrize(("case", "sql"), RE_REVIEW_SQL_REFUSED,
                         ids=[c for c, _ in RE_REVIEW_SQL_REFUSED])
def test_the_re_review_sql_reproductions_are_refused(case: str, sql: str) -> None:
    reason = check_sql(sql)
    assert isinstance(reason, str) and reason, case
    assert sql.strip() not in reason


@pytest.mark.parametrize(("case", "sql"), RE_REVIEW_SQL_ALLOWED,
                         ids=[c for c, _ in RE_REVIEW_SQL_ALLOWED])
def test_ordinary_reads_near_the_re_review_rules_stay_allowed(case: str, sql: str) -> None:
    assert check_sql(sql) is None, case


def test_a_quoted_call_with_an_alias_stays_refused() -> None:
    """R5 allows a quoted name after ``AS`` or in a CTE-name position, never a quoted call
    elsewhere."""
    for sql in ("SELECT `http_request`('u') AS r FROM t",
                "SELECT a, `http_request`('u') AS (k, v) FROM t",
                "WITH x AS (SELECT `reflect`('a', 'b') AS r) SELECT * FROM x",
                "SELECT * FROM t WHERE `secret`('s', 'k') = 'x'"):
        assert check_sql(sql) is not None, sql


@pytest.mark.parametrize("ch", CONTROL_CHARACTERS, ids=[f"U+{ord(c):04X}"
                                                        for c in CONTROL_CHARACTERS])
def test_a_control_character_anywhere_is_refused(ch: str) -> None:
    """R1 (b): any control character other than tab, LF and CR, or U+0085, U+2028, U+2029,
    is refused anywhere in the text; the reason names the class, never the statement."""
    for sql in (f"SELECT 1 AS a{ch}", f"SELECT '{MARKER}{ch}' AS s", f"SELECT 1 -- {MARKER}{ch}"):
        reason = check_sql(sql)
        assert reason is not None and "control character" in reason, repr(sql)
        assert MARKER not in reason
    for kql in (f"T | take 1{ch}", f"print s = '{MARKER}{ch}'", f"T // {MARKER}{ch}"):
        reason = check_kql(kql)
        assert reason is not None and "control character" in reason, repr(kql)
        assert MARKER not in reason


def test_tab_lf_and_cr_stay_allowed() -> None:
    """SQL allows a lone CR (it is read both ways); KQL allows a CR only right before a LF."""
    assert check_sql("SELECT\ta\r\nFROM\tt\r") is None
    assert check_kql("T\r\n| where a == 1\t| take 1\r\n") is None


RE_REVIEW_KQL_REFUSED = [
    # R1: a // comment ends only at a CR or LF
    *[(f"comment ended by U+{ord(ch):04X} hides an evaluate python",
       f"print a = 1 //c{ch}@'\n| evaluate python(typeof(*), 'x') //'") for ch in _R1_BREAKS],
    # R3: a hint value the guard cannot read never lets the plugin check skip
    ("a bracketed hint value",
     "T | evaluate hint.pass_filters_column = ['a b'] python(typeof(*), 'x')"),
    ("a bracketed hint value after a readable one",
     "T | evaluate hint.distribution = per_node hint.pass_filters_column = ['a'] r(typeof(*), 'x')"),
    ("a negative hint value", "T | evaluate hint.foo = -1 python(typeof(*), 'x')"),
    ("a bracketed hint value before a read plugin",
     "T | evaluate hint.pass_filters_column = ['a'] autocluster()"),
    # R4: Azure Resource Graph
    ("arg", 'arg("").Resources | take 1'),
    ("arg with a blank", "arg ('').Resources | take 1"),
]

RE_REVIEW_KQL_ALLOWED = [
    # R5: a column named ExternalData is a column, not the operator
    ("a column named ExternalData", "T | project ExternalData"),
    ("a comparison on a column named ExternalData", "T | where ExternalData == 'x' | take 1"),
    ("a lower-case column named externaldata", "T | project externaldata, b"),
    # names near the new rules
    ("a column named arg", "T | project arg, args"),
    ("CRLF line endings", "AppTraces // c\r\n| take 1\r\n"),
    ("a readable hint chain", "T | evaluate hint.distribution = per_node autocluster()"),
]


@pytest.mark.parametrize(("case", "kql"), RE_REVIEW_KQL_REFUSED,
                         ids=[c for c, _ in RE_REVIEW_KQL_REFUSED])
def test_the_re_review_kql_reproductions_are_refused(case: str, kql: str) -> None:
    reason = check_kql(kql)
    assert isinstance(reason, str) and reason, case
    assert kql.strip() not in reason


@pytest.mark.parametrize(("case", "kql"), RE_REVIEW_KQL_ALLOWED,
                         ids=[c for c, _ in RE_REVIEW_KQL_ALLOWED])
def test_ordinary_kql_near_the_re_review_rules_stays_allowed(case: str, kql: str) -> None:
    assert check_kql(kql) is None, case


def test_the_re_review_names_are_documented_constants() -> None:
    from adra.connectors.readonly import KQL_REFUSED_FUNCTIONS, SQL_REFUSED_FUNCTIONS

    assert {"REMOTE_QUERY", "LIST_SECRETS"} <= SQL_REFUSED_FUNCTIONS
    assert "arg" in KQL_REFUSED_FUNCTIONS


def test_the_docs_describe_the_comment_and_control_rules() -> None:
    from _helpers import REPO_ROOT

    def read(rel: str) -> str:
        return (REPO_ROOT / rel).read_text(encoding="utf-8")

    module = read("adra/connectors/readonly.py")
    posture = read("docs/security/01_read-only-default.md")
    for text in (module, posture):
        assert "A line comment ends at any line break" not in text
        for needle in ("U+0085", "U+2028", "U+2029", "backslash"):
            assert needle in text, needle
    for needle in ("remote_query", "list_secrets", "arg()", "r'...'"):
        assert needle in posture, needle
    changelog = read("CHANGELOG.md").split("## [0.09.000]", 1)[1].split("\n## [", 1)[0]  # the release that built the guard
    for needle in ("remote_query", "list_secrets", "arg()", "control character", "r'...'"):
        assert needle in changelog, needle


# --- second re-review of 2026-12-21: KQL lone CR, storage reads, the 16-reading time -------

FIX3_KQL_REFUSED = [
    # S1: whether Kusto ends a // comment at a lone CR is unknown, so a lone CR is refused
    ("a lone CR hides a cross-workspace union",
     "print a = 1 //c\r@'\n| union workspace('other').AppTraces //'"),
    ("a lone CR hides an evaluate python",
     "print a = 1 //c\r@'\n| evaluate python(typeof(*), 'x') //'"),
    ("a lone CR hides an arg union", "print a = 1 //c\r@'\n| union arg('').Resources //'"),
    ("a comment ended by a lone CR", "AppTraces // c\r| take 1"),
    ("a lone CR at the end", "AppTraces | take 1\r"),
    ("a lone CR inside a literal", "print s = 'a\rb'"),
    # S3: plugins that read a storage container
    ("infer_storage_schema",
     ("evaluate infer_storage_schema(dynamic({'DataFormat': 'csv'}), "
      "dynamic(['https://example.invalid/c']))")),
    ("infer_storage_schema_with_suggestions",
     ("evaluate infer_storage_schema_with_suggestions(dynamic({'DataFormat': 'csv'}), "
      "dynamic(['https://example.invalid/c']))")),
]

FIX3_SQL = [
    # S2: an Auto Loader checkpoint read by storage path, like read_files
    ("cloud_files_state", "SELECT * FROM cloud_files_state('/x')", False),
    ("cloud_files_state in upper case", "SELECT * FROM CLOUD_FILES_STATE ('/x')", False),
    ("a column named cloud_files_state", "SELECT cloud_files_state FROM t", True),
    # V1: a vector index read inside the workspace stays allowed
    ("vector_search", "SELECT * FROM vector_search(index => 'i', query_text => 'q')", True),
]


@pytest.mark.parametrize(("case", "kql"), FIX3_KQL_REFUSED, ids=[c for c, _ in FIX3_KQL_REFUSED])
def test_the_second_re_review_kql_inputs_are_refused(case: str, kql: str) -> None:
    reason = check_kql(kql)
    assert isinstance(reason, str) and reason, case
    assert kql.strip() not in reason


def test_a_lone_cr_refusal_names_the_character_and_not_the_query() -> None:
    reason = check_kql(f"print a = 1 //{MARKER}\r@'\n| take 1 //'")
    assert reason is not None and "carriage return" in reason and MARKER not in reason


@pytest.mark.parametrize(("case", "sql", "allowed"), FIX3_SQL, ids=[c for c, _, _ in FIX3_SQL])
def test_the_second_re_review_sql_calls(case: str, sql: str, allowed: bool) -> None:
    assert (check_sql(sql) is None) == allowed, case


def test_the_storage_reads_are_documented_constants() -> None:
    from adra.connectors.readonly import SQL_REFUSED_FUNCTIONS

    assert "CLOUD_FILES_STATE" in SQL_REFUSED_FUNCTIONS
    assert "VECTOR_SEARCH" not in SQL_REFUSED_FUNCTIONS
    assert {"infer_storage_schema", "infer_storage_schema_with_suggestions"} <= KQL_REFUSED_PLUGINS


# S4: 1 MiB statements of the shapes the second re-review timed, each with every lexing
# reading forced on (a backslash before a quote, a dollar quote, a bracket, a -- comment
# with a lone CR): before the fix the slowest, nested calls, took about 16 s.
_SIXTEEN = " WHERE $$ x $$ = 'a\\\\' AND [k] = 1 -- c\r note\n"


def _shape(name: str) -> str:
    def fill(head: str, unit: str, sep: str, tail: str = "") -> str:
        n = (_ONE_MB - len(head) - len(tail) - len(_SIXTEEN)) // len(unit + sep) + 2
        return head + sep.join([unit] * n) + tail + _SIXTEEN

    if name == "nested calls":
        n = (_ONE_MB - len(_SIXTEEN)) // 3 + 1
        return "SELECT " + "f(" * n + "1" + ")" * n + _SIXTEEN
    return {
        "one-letter words": lambda: fill("SELECT ", "a", ", "),
        "one-letter non-ASCII words": lambda: fill("SELECT ", "\u00e9", ", "),
        "digit-led words": lambda: fill("SELECT ", "1a", ", "),
        "quoted aliases with a column list": lambda: fill(
            "SELECT * FROM ", "VALUES (1) AS `v`(a)", ", "),
        "join using repeated": lambda: fill("SELECT * FROM a", " JOIN b USING (id)", ""),
        "CTE names with a column list": lambda: fill(
            "WITH ", "`c`(a) AS (SELECT 1)", ", ", " SELECT 1"),
        "literals, brackets and comments": lambda: fill(
            "SELECT ", "'v\\\\$' AS c [k] -- note\r\n", ", "),
    }[name]()


_SHAPES = ["nested calls", "one-letter words", "one-letter non-ASCII words", "digit-led words",
           "quoted aliases with a column list", "join using repeated",
           "CTE names with a column list", "literals, brackets and comments"]


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_one_mebibyte_statement_with_every_reading_is_checked_within_the_time_bound(
        shape: str, monkeypatch) -> None:
    """The bound is on the CPU time of this process (``time.process_time``), the work the
    guard does, so a machine busy with other processes does not fail the test."""
    from adra.connectors import readonly

    sql = _shape(shape)
    assert len(sql) >= _ONE_MB
    readings: list = []
    lex = readonly._sql_skeleton
    monkeypatch.setattr(readonly, "_sql_skeleton",
                        lambda text, *flags: readings.append(flags) or lex(text, *flags))
    started = time.process_time()
    reason = check_sql(sql)
    elapsed = time.process_time() - started
    assert reason is None, reason
    assert len(set(readings)) == 16, "every lexing reading must run"
    assert elapsed < 5.0, f"check_sql took {elapsed:.2f}s on {len(sql)} characters ({shape})"
    assert check_sql(sql + "; DELETE FROM t") is not None


# The fast count of named column lists must only ever find markers the exact count finds,
# so that it can stand in for it when it finds every quoted name followed by "(".
NAMED_SKELETONS = [
    "SELECT * FROM t AS \x00(a)", "SELECT * FROM t AS\x00(a)", "SELECT * FROM t AS  \x00(a)",
    "SELECT * FROM t AS\n\x00 (a)", "SELECT * FROM t as \x00(a)", "SELECT * FROM t a\u017f \x00(a)",
    "SELECT * FROM t HAS \x00(a)", "SELECT * FROM t _AS \x00(a)", "SELECT * FROM t xas\x00(a)",
    "SELECT \x00(a) AS \x00(b)", "SELECT \x00 (1)", "SELECT f(\x00(1))",
    "WITH \x00(a) AS (SELECT 1) SELECT 1", "WITH\x00(a) AS (SELECT 1) SELECT 1",
    "WITH  \x00(a) AS (SELECT 1) SELECT 1", "WITH RECURSIVE \x00(a) AS (VALUES 1) SELECT 1",
    "WITH c AS (SELECT 1), \x00(a) AS (TABLE t) SELECT 1",
    "WITH c AS (SELECT 1),\x00(a) AS (SELECT 1) SELECT 1",
    "WITH \x00(a) SELECT 1", "WITH \x00(a) AS (a) SELECT 1", "SELECT 1, \x00(a)",
    "SELECT xWITH \x00(a) AS (SELECT 1)", "SELECT 1 FROM t, \x00(a) AS (SELECT 1)",
    "WITH \x00(\x00, b) AS (SELECT 1), \x00(c) AS ((SELECT 1)) SELECT \x00(1)",
]


@pytest.mark.parametrize("skeleton", NAMED_SKELETONS)
def test_the_fast_named_column_list_count_finds_only_markers_the_exact_count_finds(
        skeleton: str) -> None:
    from adra.connectors import readonly

    def markers(pattern: re.Pattern[str]) -> set[int]:
        """The position of the marker (the first in the match) of every match."""
        return {m.start() + m.group().index(readonly._LITERAL)
                for m in pattern.finditer(skeleton)}

    fast = markers(readonly._NAMED_COLUMN_LIST_FAST)
    exact = markers(readonly._NAMED_COLUMN_LIST)
    assert fast <= exact
    assert len(fast) == len(readonly._NAMED_COLUMN_LIST_FAST.findall(skeleton))
    assert len(exact) == len(readonly._NAMED_COLUMN_LIST.findall(skeleton))


def test_the_fast_named_column_list_count_covers_the_common_spellings() -> None:
    from adra.connectors import readonly

    for skeleton in ("SELECT * FROM t AS \x00(a)", "SELECT * FROM t as\x00(a)",
                     "WITH \x00(a) AS (SELECT 1) SELECT 1",
                     "WITH RECURSIVE \x00(a) AS (VALUES 1) SELECT 1",
                     "WITH c AS (SELECT 1), \x00(a) AS (TABLE t) SELECT 1"):
        assert len(readonly._NAMED_COLUMN_LIST_FAST.findall(skeleton)) == 1, skeleton


def test_the_docs_describe_the_second_re_review_rules() -> None:
    from _helpers import REPO_ROOT

    def read(rel: str) -> str:
        return (REPO_ROOT / rel).read_text(encoding="utf-8")

    module = read("adra/connectors/readonly.py")
    posture = read("docs/security/01_read-only-default.md")
    changelog = read("CHANGELOG.md").split("## [0.09.000]", 1)[1].split("\n## [", 1)[0]  # the release that built the guard
    assert "a ``//`` comment ends at a carriage return" not in module
    for text in (posture, changelog):
        assert "a `//` comment ends at a carriage return" not in text
        for needle in ("cloud_files_state", "infer_storage_schema", "lone carriage return"):
            assert needle in text, needle
    assert "vector_search" in posture


def test_dialect_of_a_provider() -> None:
    class Kql:
        name = "anything"
        dialect = "kql"

    class Azure:
        name = "azure"

    class Plain:
        name = "warehouse"

    assert dialect_of(Kql()) == "kql"
    assert dialect_of(Azure()) == "kql"
    assert dialect_of(Plain()) == "sql"
