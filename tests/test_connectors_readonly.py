"""Issue 54: the read guard of every data connector (``adra.connectors.readonly``).

One pure function per query dialect: ``check_sql(text)`` and ``check_kql(text)`` return
``None`` for one allowed read statement or the reason for a refusal. A refusal never quotes
the statement. Every edge case of the issue is one parametrized case below: casing,
comments in every position, write keywords inside string literals, identifiers and quoted
identifiers, a write after ``WITH``, several statements, empty and comment-only text, a
non-breaking space and a statement of 1 MB under a time bound.
"""

from __future__ import annotations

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
    # backslashes and dollar signs in literals make every lexing variant run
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
