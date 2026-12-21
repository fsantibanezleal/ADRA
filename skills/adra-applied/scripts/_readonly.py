"""The read guard of every data connector (issue 54): one pure check per query dialect.

:func:`check_sql` and :func:`check_kql` return ``None`` for one allowed read statement, or
the reason the statement is refused. A reason names the rule and, for a refused keyword,
the keyword from the lists below; it never quotes the statement. :func:`guard` raises
:class:`ReadOnlyViolation` (a ``PermissionError``) for a refused statement unless the
caller passes ``allow_write=True`` in code. Every data connector calls it before anything
else, whatever its ``allow_external`` says, and the experiment probes call the same checks
(:func:`adra.tools.probe_tools.refusal`).

Both dialects first refuse a text that holds a control character other than tab, LF and
CR (U+0000 to U+0008, U+000B, U+000C, U+000E to U+001F, U+007F) or the line separators
U+0085, U+2028 and U+2029, anywhere: engines disagree on whether those end a comment.

SQL (Databricks SQL and the emulator's SQLite), allowed: exactly one statement once ``--``
and ``/* */`` comments outside string literals and one trailing ``;`` are set aside. Its
first keyword (after any opening parentheses) is one of :data:`SQL_READ_KEYWORDS`, and no
keyword of :data:`SQL_REFUSED_KEYWORDS` appears as a token outside string literals and
quoted identifiers, so ``WITH ... INSERT`` and ``SELECT ... INTO`` are refused. No function
of :data:`SQL_REFUSED_FUNCTIONS`, or whose name starts with one of
:data:`SQL_REFUSED_FUNCTION_PREFIXES`, is called (an outbound request, a model call, a
secret, JVM reflection, a file or stream source, a remote query, a SQLite extension); no
quoted or computed name is called (a literal, a quoted identifier or a ``)`` followed by
``(``), except a quoted alias after ``AS`` or a quoted CTE name with its column list; and no
``USING`` is followed by a literal, with or without a prefix such as the raw ``r'...'``
(a script transform). Single and double quotes delimit literals (doubled-quote escapes),
backticks delimit quoted identifiers. A ``--`` comment ends at a carriage return or a line
feed, and a backslash right before a line feed continues it (Spark's lexer). The engines lex
some text differently (backslash escapes in Spark, dollar quoting, ``[name]`` identifiers
and a ``--`` comment that only a line feed ends in SQLite), so the statement is read in each
of those ways and allowed only when every reading allows it. What no reading models is
refused: an optimizer hint (``/*+``, which Spark lexes as code), an executable comment
(``/*!``), a nested or unterminated block comment, an unterminated literal.

KQL (Azure Monitor Log Analytics), allowed: one query (at most one trailing ``;``) that
does not start with a control command (a first token starting with ``.``), holds no
control command after a pipe or a blank, holds none of :data:`KQL_REFUSED_COMMANDS` as a
``.name`` token anywhere outside string literals, evaluates no plugin of
:data:`KQL_REFUSED_PLUGINS` or starting with :data:`KQL_REFUSED_PLUGIN_PREFIXES` (code
execution, an outbound request, a model call) and no plugin behind a hint the guard cannot
read, uses no operator of :data:`KQL_REFUSED_OPERATORS` (``externaldata``, a name followed
by ``(`` or ``[``) and calls no cross-resource function of :data:`KQL_REFUSED_FUNCTIONS` (a
binding is approved for one resource only). KQL string literals: ``'...'`` and ``"..."``
with backslash escapes, verbatim ``@'...'`` and ``@"..."`` with doubled-quote escapes, and
multi-line ``````...``````; a ``//`` comment ends at a carriage return or a line feed; a
``~~~`` outside a literal is refused.

The guard models the lexers it names; it is not a parser. It is a second line of defence:
back every connector with a read-only grant.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from typing import Any

__all__ = [
    "DIALECTS",
    "KQL_REFUSED_COMMANDS",
    "KQL_REFUSED_FUNCTIONS",
    "KQL_REFUSED_OPERATORS",
    "KQL_REFUSED_PLUGINS",
    "KQL_REFUSED_PLUGIN_PREFIXES",
    "SQL_READ_KEYWORDS",
    "SQL_REFUSED_FUNCTIONS",
    "SQL_REFUSED_FUNCTION_PREFIXES",
    "SQL_REFUSED_KEYWORDS",
    "ExternalCallsDisabled",
    "ReadOnlyViolation",
    "check",
    "check_kql",
    "check_sql",
    "dialect_of",
    "guard",
    "require_flag",
]

#: The query dialects of the data connectors: ``sql`` (Databricks, the emulator, the
#: Databricks CLI connector) and ``kql`` (Azure Monitor).
DIALECTS: tuple[str, ...] = ("sql", "kql")

#: The first keyword of an allowed SQL statement.
SQL_READ_KEYWORDS: frozenset[str] = frozenset(
    {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "VALUES", "TABLE"})

#: Write and control keywords refused anywhere outside literals and quoted identifiers.
#: ``ATTACH``, ``DETACH``, ``PRAGMA``, ``EXEC`` and ``EXECUTE`` were refused by the probe
#: check before issue 54 and stay refused.
SQL_REFUSED_KEYWORDS: frozenset[str] = frozenset({
    "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP", "TRUNCATE",
    "REPLACE", "GRANT", "REVOKE", "OPTIMIZE", "VACUUM", "SET", "RESET", "USE", "CALL",
    "COPY", "REFRESH", "MSCK", "CACHE", "UNCACHE", "RESTORE", "CLONE", "ANALYZE", "REPAIR",
    "LOAD", "INTO", "ATTACH", "DETACH", "PRAGMA", "EXEC", "EXECUTE",
})

#: KQL control commands refused anywhere outside string literals, even as a member
#: (``x.drop``); any other control command is refused at the start, after a pipe or a blank.
KQL_REFUSED_COMMANDS: frozenset[str] = frozenset(
    {"set", "append", "drop", "create", "alter", "ingest"})

#: SQL functions refused when called (a name followed by ``(``) outside literals: an
#: outbound request, a secret or the list of secrets, JVM reflection, a file source, a query
#: run on another database (``remote_query``), a SQLite extension. A column of the same name
#: (no ``(`` after it) stays allowed.
SQL_REFUSED_FUNCTIONS: frozenset[str] = frozenset({
    "HTTP_REQUEST", "SECRET", "TRY_SECRET", "LIST_SECRETS", "REFLECT", "TRY_REFLECT",
    "JAVA_METHOD", "READ_FILES", "REMOTE_QUERY", "LOAD_EXTENSION",
})

#: Name prefixes of refused SQL functions: ``ai_*`` (a model or service call) and ``read_*``
#: (a file or stream source such as ``read_files`` or ``read_kafka``).
SQL_REFUSED_FUNCTION_PREFIXES: tuple[str, ...] = ("AI_", "READ_")

#: KQL plugins that run code or reach another service; ``evaluate`` of one is refused.
KQL_REFUSED_PLUGINS: frozenset[str] = frozenset({
    "python", "r", "sql_request", "mysql_request", "postgresql_request",
    "cosmosdb_sql_request", "azure_digital_twins_query_request", "http_request",
    "http_request_post",
})

#: Name prefixes of refused KQL plugins: ``ai_*`` (a model call, such as ``ai_embeddings``).
KQL_REFUSED_PLUGIN_PREFIXES: tuple[str, ...] = ("ai_",)

#: KQL operators refused outside literals when followed by ``(`` or ``[`` (the operator's
#: syntax): an outbound read of external data. A column of the same name stays allowed.
KQL_REFUSED_OPERATORS: frozenset[str] = frozenset({"externaldata", "external_data"})

#: KQL functions refused when called: they reach another cluster, database, workspace,
#: application, resource, external table or Azure Resource Graph (``arg``); a binding is
#: approved for one resource only.
KQL_REFUSED_FUNCTIONS: frozenset[str] = frozenset({
    "adx", "cluster", "database", "workspace", "app", "resource", "external_table", "arg",
})

_READ_LIST = "SELECT, WITH, SHOW, DESCRIBE, DESC, EXPLAIN, VALUES or TABLE"
_LITERAL = "\x00"  # stands for a string literal or a quoted identifier in the skeleton
# Refused anywhere in either dialect: control characters other than tab, LF and CR, and the
# line separators engines may or may not read as the end of a comment.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]")
_CONTROL_REASON = ("a control character or line separator other than tab, LF and CR "
                   "(U+0000 to U+001F, U+007F, U+0085, U+2028, U+2029)")
_WORD = re.compile(r"\w+")
_LEADING_DIGITS = re.compile(r"^\d+")
_FIRST = re.compile(r"[\s(]*(\w+)?")
# a word followed by "(": a call
_CALL = re.compile(r"(?<!\w)(\w++)\s*+\(")
# what follows a USING that starts a script transform: a literal, maybe with a prefix
# written against it (Spark's raw r'...', a hex X'...')
_USING_LITERAL = re.compile(r"\s*+\w*+" + _LITERAL)
# a call of a quoted or computed name: a literal, a quoted identifier or ")" then "(", with
# the word or comma before it (an alias after AS, a CTE name after WITH or a comma)
_QUOTED_CALL = re.compile(r"(?:((?<!\w)\w++|,)\s*+)?([" + _LITERAL + r")])\s*+\(")
# a CTE's column list and body: "(a, b) AS (SELECT ...", not a multi-alias "AS (a, b)"
_CTE_TAIL = re.compile(
    r"\(\s*+(?:\w++|" + _LITERAL + r")(?:\s*+,\s*+(?:\w++|" + _LITERAL + r"))*+\s*+\)"
    r"\s*+AS\s*+\(\s*+(?:\(|(?:SELECT|WITH|VALUES|TABLE|FROM)(?!\w)(?!\s*+[),]))",
    re.IGNORECASE)
# when a -- comment ends at a different place in SQLite (a line feed only) than in Spark
_SQLITE_COMMENT_DIFFERS = re.compile(r"\r(?!\n)|\\\n")


class ReadOnlyViolation(PermissionError):
    """A statement the read guard refuses. ``reason`` never quotes the statement."""

    def __init__(self, dialect: str, reason: str) -> None:
        self.dialect = dialect
        self.reason = reason
        super().__init__(f"read guard ({dialect.upper()}): refused {reason}; data connectors "
                         "are read-only (allow_write is an argument a caller sets in code, "
                         "never a binding, a tool or an environment setting)")


class ExternalCallsDisabled(PermissionError):
    """A connector built with ``allow_external=False`` was asked to send a query: nothing
    was sent, and no client, credential or process was used."""

    def __init__(self, connector: str) -> None:
        self.connector = connector
        super().__init__(f"{connector}: allow_external is false, so no query leaves the "
                         "machine (no client, credential or process was used); build the "
                         "connector with allow_external=True to send read queries")


def require_flag(name: str, value: object) -> bool:
    """``value`` when it is a ``bool``, else ``ValueError`` naming the setting: a binding's
    string ``"false"`` (or ``0``, ``None``) never turns a connector on or lifts its guard."""
    if isinstance(value, bool):
        return value
    raise ValueError(f"{name} must be a bool (true or false), not {type(value).__name__}; "
                     "a string or a number is refused so that it never enables anything")


# --- SQL ---------------------------------------------------------------------------------


def _sql_lexer(backslash: bool, dollar: bool, bracket: bool,
               sqlite_comment: bool) -> re.Pattern[str]:
    """One token per match: a comment start, a literal or quoted identifier, a dollar-quote
    opener, a ``;``, a quote with no end, or a run of plain text. ``bracket`` reads
    ``[name]`` as a quoted identifier (SQLite). A ``--`` comment ends at a CR or LF and a
    backslash right before a LF continues it (Spark's ``SIMPLE_COMMENT``), or, with
    ``sqlite_comment``, ends only at a LF (SQLite)."""
    no_backslash = "\\\\" if backslash else ""  # regex text that excludes a backslash
    escape = r"|\\." if backslash else ""        # a backslash escapes the next character
    quoted = [
        rf"'(?:[^'{no_backslash}]|''{escape})*+'",
        rf'"(?:[^"{no_backslash}]|""{escape})*+"',
        r"`(?:[^`]|``)*+`",
    ]
    if bracket:
        quoted.append(r"\[[^\]]*+\]")  # SQLite: no escape, ends at the first ]
    quotes = "'\"`" + ("[" if bracket else "")
    special = re.escape(quotes + ";/-" + ("$" if dollar else ""))
    line = r"--[^\n]*+" if sqlite_comment else r"--(?:\\\n|[^\r\n])*+"
    parts = [
        rf"(?P<line>{line})",
        r"(?P<block>/\*)",
        rf"(?P<lit>{'|'.join(quoted)})",
    ]
    if dollar:
        parts.append(r"(?P<dollar>\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$)")
    parts += [
        r"(?P<semi>;)",
        rf"(?P<quote>[{re.escape(quotes)}])",
        rf"(?P<plain>[^{special}]++|[-/$])",
    ]
    return re.compile("|".join(parts), re.DOTALL)


_SQL_LEXERS = {(b, d, k, s): _sql_lexer(b, d, k, s)
               for b in (False, True) for d in (False, True) for k in (False, True)
               for s in (False, True)}


def _sql_skeleton(text: str, backslash: bool, dollar: bool, bracket: bool,
                  sqlite_comment: bool) -> str | tuple[str]:
    """The statement with comments as blanks and literals as one marker character, or a
    one-element tuple holding the refusal reason of a malformed statement."""
    lexer = _SQL_LEXERS[(backslash, dollar, bracket, sqlite_comment)]
    out: list[str] = []
    pos, end = 0, len(text)
    while pos < end:
        m = lexer.match(text, pos)
        kind, nxt = m.lastgroup, m.end()
        if kind == "plain":
            out.append(m.group())
        elif kind == "line":
            out.append(" ")
        elif kind == "block":
            if text.startswith("!", nxt):
                return ("an executable comment (/*!)",)
            if text.startswith("+", nxt):
                return ("an optimizer hint (/*+), which the engine reads as code",)
            close = text.find("*/", nxt)
            if close < 0:
                return ("an unterminated block comment",)
            if text.find("/*", nxt, close + 1) >= 0:
                return ("a nested block comment",)
            out.append(" ")
            nxt = close + 2
        elif kind == "lit":
            out.append(_LITERAL)
        elif kind == "dollar":
            close = text.find(m.group(), nxt)
            if close < 0:
                return ("an unterminated dollar-quoted literal",)
            out.append(_LITERAL)
            nxt = close + len(m.group())
        elif kind == "semi":
            out.append(";")
        else:  # quote: a literal or quoted identifier with no end
            return ("an unterminated string literal or quoted identifier",)
        pos = nxt
    return "".join(out)


def _keyword(word: str) -> str:
    """The keyword spelling an engine may read in ``word`` (case-insensitive, compatibility
    characters folded)."""
    if not word.isascii():
        word = unicodedata.normalize("NFKC", word)
    return word.upper()


def _statements(skeleton: str) -> str | None:
    """Refusal for more or less than one statement in a skeleton, else ``None``."""
    head, sep, tail = skeleton.partition(";")
    if sep and tail.strip():
        return "more than one statement"
    if not head.strip():
        return "an empty statement (no text outside comments)"
    return None


def _spellings(word: str) -> tuple[str, ...]:
    """The keyword spellings an engine may read in ``word``: as is and without leading
    digits (``1delete``), case-insensitive, compatibility characters folded."""
    return (_keyword(word), _keyword(_LEADING_DIGITS.sub("", word)))


def _refused_call(skeleton: str) -> str | None:
    """Refusal for a call of a refused function, of a quoted or computed name, or a
    ``USING`` followed by a literal (a script transform), else ``None``."""
    for m in _WORD.finditer(skeleton):
        if "USING" in _spellings(m.group()) and _USING_LITERAL.match(skeleton, m.end()):
            return "USING followed by a literal (a script transform)"
    for m in _CALL.finditer(skeleton):
        for key in _spellings(m.group(1)):
            if key in SQL_REFUSED_FUNCTIONS:
                return (f"a call of the function {key.lower()}, which reaches another "
                        "service, a secret, a file or the runtime")
            for prefix in SQL_REFUSED_FUNCTION_PREFIXES:
                if key.startswith(prefix):
                    return (f"a call of a function named {prefix.lower()}*, which reaches "
                            "a model, another service or a file")
    for m in _QUOTED_CALL.finditer(skeleton):
        if not _named_column_list(skeleton, m):
            return "a call of a quoted or computed function name"
    return None


def _named_column_list(skeleton: str, m: re.Match[str]) -> bool:
    """Whether a quoted name followed by ``(`` is an alias or a CTE name with its column
    list rather than a call: after ``AS``, or after ``WITH``, ``RECURSIVE`` or a comma when
    a CTE body (``AS (SELECT ...``) follows the list."""
    before = (m.group(1) or "").upper()
    if m.group(2) != _LITERAL or not before:
        return False
    if before == "AS":
        return True
    if before in {"WITH", "RECURSIVE", ","}:
        return _CTE_TAIL.match(skeleton, m.end() - 1) is not None
    return False


def _check_sql_once(text: str, backslash: bool, dollar: bool, bracket: bool,
                    sqlite_comment: bool) -> str | None:
    skeleton = _sql_skeleton(text, backslash, dollar, bracket, sqlite_comment)
    if isinstance(skeleton, tuple):
        return skeleton[0]
    if (why := _statements(skeleton)) is not None:
        return why
    first = _FIRST.match(skeleton).group(1)
    if first is None or _keyword(first) not in SQL_READ_KEYWORDS:
        return f"a statement that does not start with a read keyword ({_READ_LIST})"
    for word in set(_WORD.findall(skeleton)):
        for key in _spellings(word):
            if key in SQL_REFUSED_KEYWORDS:
                return f"the write or control keyword {key} outside a string literal"
    return _refused_call(skeleton)


def check_sql(text: str) -> str | None:
    """``None`` when ``text`` is one read-only SQL statement, else the reason it is refused
    (see the module docstring). The reason never quotes ``text``."""
    text = text if isinstance(text, str) else str(text or "")
    if _CONTROL.search(text) is not None:
        return _CONTROL_REASON
    backslash = (False, True) if "\\" in text else (False,)
    dollar = (False, True) if "$" in text else (False,)
    bracket = (False, True) if "[" in text else (False,)
    comment = ((False, True) if "--" in text and _SQLITE_COMMENT_DIFFERS.search(text)
               else (False,))
    for b, d, k, s in itertools.product(backslash, dollar, bracket, comment):
        if (why := _check_sql_once(text, b, d, k, s)) is not None:
            return why
    return None


# --- KQL ---------------------------------------------------------------------------------

_KQL_LEXER = re.compile(
    r"(?P<line>//[^\r\n]*+)"                  # a comment ends at a CR or a LF
    r"|(?P<multi>```)"
    r"|(?P<lit>@'(?:[^']|'')*+'"              # verbatim: no backslash escape, doubled quote
    r'|@"(?:[^"]|"")*+"'
    r"|'(?:[^'\\\n]|\\.)*+'"                  # regular: backslash escapes, one line
    r'|"(?:[^"\\\n]|\\.)*+")'
    r"|(?P<semi>;)"
    r"|(?P<quote>@?['\"])"
    r"|(?P<plain>[^'\"`;/@]++|[`/@])",
    re.DOTALL)
# a control command: a dot that starts a name, not a member access (``x.y``, ``f(x).y``,
# ``a[0].y``) or a number (``.5``)
_KQL_CONTROL = re.compile(r"(?<![\w)\]])\.\s*[A-Za-z]")
_KQL_NAMED = re.compile(r"\.\s*(" + "|".join(sorted(KQL_REFUSED_COMMANDS)) + r")(?![\w])",
                        re.IGNORECASE)
_KQL_EVALUATE = re.compile(r"(?<![\w.])evaluate(?![\w])", re.IGNORECASE)
_KQL_HINTS = re.compile(r"\s*+(?:hint\s*+\.\s*+\w++\s*+=\s*+(?:\w++|\x00)\s*+)*+",
                        re.IGNORECASE)
# an operator or function name followed by "(" or "["
_KQL_APPLIED = re.compile(r"(?<!\w)(\w++)\s*+[(\[]")


def _kql_skeleton(text: str) -> str | tuple[str]:
    out: list[str] = []
    pos, end = 0, len(text)
    while pos < end:
        m = _KQL_LEXER.match(text, pos)
        kind, nxt = m.lastgroup, m.end()
        if kind == "plain":
            out.append(m.group())
        elif kind == "line":
            out.append(" ")
        elif kind == "multi":
            close = text.find("```", nxt)
            if close < 0:
                return ("an unterminated multi-line string literal",)
            out.append(_LITERAL)
            nxt = close + 3
        elif kind == "lit":
            out.append(_LITERAL)
        elif kind == "semi":
            out.append(";")
        else:  # quote
            return ("an unterminated string literal",)
        pos = nxt
    return "".join(out)


def check_kql(text: str) -> str | None:
    """``None`` when ``text`` is one read-only KQL query, else the reason it is refused
    (see the module docstring). The reason never quotes ``text``."""
    text = text if isinstance(text, str) else str(text or "")
    if _CONTROL.search(text) is not None:
        return _CONTROL_REASON
    skeleton = _kql_skeleton(text)
    if isinstance(skeleton, tuple):
        return skeleton[0]
    if (why := _statements(skeleton)) is not None:
        return why
    if skeleton.lstrip().startswith("."):
        return "a control command (a query that starts with '.')"
    if (m := _KQL_NAMED.search(skeleton)) is not None:
        return f"the control command .{m.group(1).lower()}"
    if _KQL_CONTROL.search(skeleton) is not None:
        return "a control command (a '.name' token after a pipe or a blank)"
    if "~~~" in skeleton:
        return "a ~~~ delimiter outside a string literal"
    for m in _KQL_APPLIED.finditer(skeleton):
        name = m.group(1).lower()
        if name in KQL_REFUSED_OPERATORS:
            return "the externaldata operator, which reads data from outside the workspace"
        if name in KQL_REFUSED_FUNCTIONS and m.group().endswith("("):
            return (f"a call of the cross-resource function {name}(), which reaches beyond "
                    "the one approved resource")
    return _refused_plugin(skeleton)


def _refused_plugin(skeleton: str) -> str | None:
    """Refusal for an ``evaluate`` of a refused plugin, or of a plugin behind a hint the
    chain cannot read (a bracketed or signed value: the next word is then ``hint``), else
    ``None``. Matched in place, so the scan is linear: an ``evaluate`` inside a hint chain
    is a hint value whose own chain ends at the same plugin, so the search resumes after
    the chain."""
    pos = 0
    while (m := _KQL_EVALUATE.search(skeleton, pos)) is not None:
        hints = _KQL_HINTS.match(skeleton, m.end())
        plugin = _WORD.match(skeleton, hints.end())
        if plugin is None:
            return "an evaluate whose plugin cannot be read"
        name = plugin.group().lower()
        if name == "hint":  # a hint the chain could not read: its plugin is unknown
            return "an evaluate hint whose value the guard cannot read"
        if name in KQL_REFUSED_PLUGINS:
            return f"evaluate of the plugin {name}, which runs code or calls another service"
        for prefix in KQL_REFUSED_PLUGIN_PREFIXES:
            if name.startswith(prefix):
                return f"evaluate of an {prefix}* plugin, which calls a model or another service"
        pos = max(m.end(), hints.end())
    return None


# --- dispatch ----------------------------------------------------------------------------

_CHECKS = {"sql": check_sql, "kql": check_kql}


def check(text: str, dialect: str) -> str | None:
    """:func:`check_sql` or :func:`check_kql` by ``dialect`` (``ValueError`` for another)."""
    try:
        fn = _CHECKS[dialect]
    except KeyError:
        raise ValueError(f"unknown query dialect {dialect!r}; known: {list(DIALECTS)}") from None
    return fn(text)


def guard(text: str, dialect: str, *, allow_write: bool = False) -> None:
    """Raise :class:`ReadOnlyViolation` when the read guard refuses ``text``, unless the
    caller passes ``allow_write=True`` in code (no ADRA code path does)."""
    if allow_write:
        return
    reason = check(text, dialect)
    if reason is not None:
        raise ReadOnlyViolation(dialect, reason)


def dialect_of(provider: Any) -> str:
    """The query dialect of a data provider: its ``dialect`` attribute when it declares
    one, ``kql`` for a provider named ``azure``, else ``sql``."""
    declared = getattr(provider, "dialect", None)
    if declared in DIALECTS:
        return str(declared)
    return "kql" if str(getattr(provider, "name", "")) == "azure" else "sql"
