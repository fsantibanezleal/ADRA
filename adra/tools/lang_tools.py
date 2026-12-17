"""Language / session-leak scanner (deterministic), driven by a language policy (I-12).

Two binding rules, checked without an LLM:

- Persisted content is in an allowed language (by default English only).
- No AI-session leak (no "Claude", "co-authored-by", etc.) in commits / PRs / docs.

The rules come from a :class:`LanguagePolicy`: the built-in default reproduces the
English-only rule; rules packs (``language.yaml``) add per-path and per-artifact-kind
rules, extra language markers and extra leak patterns, and the last matching rule wins.
On a diff only the ADDED lines are scanned (:func:`scan_diff`): a context line or a removed
line in another language is not part of the change, so it never blocks. A finding names
the file and the line of the first offending added line and lists every location in its
evidence.
"""

from __future__ import annotations

import fnmatch
import re
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from adra.state import Severity, ToolResult, finding

ArtifactKind = Literal["code", "comment", "doc", "commit", "wiki", "ui-string"]
ARTIFACT_KINDS: tuple[str, ...] = ("code", "comment", "doc", "commit", "wiki", "ui-string")

# High-signal Spanish markers (function words). Kept conservative to avoid flagging
# Spanish proper nouns embedded in otherwise-English text.
_SPANISH_WORDS = {
    "el", "la", "los", "las", "una", "unos", "unas", "del", "para", "pero",
    "porque", "cuando", "donde", "esto", "esta", "este", "como", "mas", "muy",
    "sin", "con", "sobre", "tambien", "ademas", "segun", "cada", "entre",
    "cambio", "cambios", "archivo", "archivos", "salida", "fuente", "fuentes",
    "validacion", "objetivo", "resumen", "tarea", "tareas",
}
_ACCENTS = re.compile(r"[áéíóúñ¿¡]", re.IGNORECASE)
_LANGUAGE_NAMES = {"es": "Spanish", "en": "English"}
_DEFAULT_LEAKS: tuple[tuple[str, str], ...] = (
    ("co_authored_by", r"co-?authored-?by"),
    ("assistant_name", r"\bclaude\b"),
    ("vendor_name", r"anthropic"),
    ("generated_with_ai", r"generated with .*(claude|ai)"),
    ("as_an_ai", r"\bas an ai\b"),
)
_DOC_EXT = (".md", ".rst", ".txt", ".adoc")
_COMMENT_PREFIXES = ("#", "//", "/*", "*", "--", "<!--", ";")
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_META = ("diff --git", "index ", "deleted file mode", "new file mode", "similarity index",
         "rename from", "rename to", "old mode", "new mode", "Binary files")


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LeakPattern(_Frozen):
    """One AI-session-leak pattern (a case-insensitive regular expression)."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    pattern: str

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, value: str) -> str:
        re.compile(value)
        return value


class LanguageRule(_Frozen):
    """Which languages a path or artifact kind may use. A rule with no ``paths`` matches
    every path; with no ``kinds``, every kind. The last matching rule wins."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    paths: tuple[str, ...] = ()
    kinds: tuple[ArtifactKind, ...] = ()
    allowed: tuple[str, ...] = ("en",)
    check_leaks: bool = True


class LanguagePolicy(_Frozen):
    """The language policy of a run (the default reproduces the English-only rule)."""

    kind_globs: dict[ArtifactKind, tuple[str, ...]] = Field(default_factory=dict)
    rules: tuple[LanguageRule, ...] = ()
    leak_patterns: tuple[LeakPattern, ...] = ()
    markers: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    def merged(self, other: LanguagePolicy) -> LanguagePolicy:
        """This policy followed by ``other`` (a later pack wins: kind globs per kind,
        rules appended so they match last, leak patterns and markers by id)."""
        leaks = {p.id: p for p in self.leak_patterns}
        leaks.update({p.id: p for p in other.leak_patterns})
        markers = {k: tuple(v) for k, v in self.markers.items()}
        for lang, words in other.markers.items():
            markers[lang] = tuple(sorted(set(markers.get(lang, ())) | set(words)))
        return LanguagePolicy(kind_globs={**self.kind_globs, **other.kind_globs},
                              rules=self.rules + other.rules,
                              leak_patterns=tuple(leaks.values()), markers=markers)

    def rule_for(self, path: str, kind: str) -> tuple[tuple[str, ...], bool, str]:
        """``(allowed languages, check leaks, rule id)`` for a path and artifact kind."""
        allowed, leaks, rule_id = ("en",), True, "default"
        for rule in self.rules:
            if rule.paths and not any(path_match(path, g) for g in rule.paths):
                continue
            if rule.kinds and kind not in rule.kinds:
                continue
            allowed, leaks, rule_id = rule.allowed, rule.check_leaks, rule.id
        return allowed, leaks, rule_id

    def leaks(self) -> list[tuple[str, re.Pattern[str]]]:
        merged = dict(_DEFAULT_LEAKS)
        merged.update({p.id: p.pattern for p in self.leak_patterns})
        return [(pid, _compiled(pattern)) for pid, pattern in merged.items()]

    def languages(self) -> dict[str, frozenset[str]]:
        words = {"es": set(_SPANISH_WORDS)}
        for lang, extra in self.markers.items():
            words.setdefault(lang, set()).update(w.lower() for w in extra)
        return {lang: frozenset(ws) for lang, ws in words.items() if lang != "en"}


DEFAULT_POLICY = LanguagePolicy()


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def path_match(path: str, glob: str) -> bool:
    """``fnmatch`` on a forward-slash path; a leading ``**/`` also matches at the root."""
    path = path.replace("\\", "/")
    if fnmatch.fnmatchcase(path, glob):
        return True
    return glob.startswith("**/") and fnmatch.fnmatchcase(path, glob[3:])


def _active_policy() -> LanguagePolicy:
    from adra import runtime

    ctx = runtime.current()
    rules = getattr(ctx.settings, "rules", None) if ctx is not None else None
    return rules.language if rules is not None else DEFAULT_POLICY


def classify_kind(path: str, line: str, policy: LanguagePolicy | None = None) -> str:
    """The artifact kind of one line of ``path``: a kind glob of the policy, ``doc`` for
    documentation files, ``comment`` for a comment line, ``code`` otherwise."""
    policy = policy or DEFAULT_POLICY
    for kind, globs in policy.kind_globs.items():
        if any(path_match(path, g) for g in globs):
            return kind
    if path.lower().endswith(_DOC_EXT):
        return "doc"
    if line.strip().startswith(_COMMENT_PREFIXES):
        return "comment"
    return "code"


def _markers(text: str, policy: LanguagePolicy) -> dict[str, list[str]]:
    lowered = text.lower()
    found: dict[str, list[str]] = {}
    for lang, words in policy.languages().items():
        hits = sorted(w for w in words if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", lowered))
        if lang == "es" and _ACCENTS.search(text):
            hits = hits or []
            found.setdefault(lang, hits)
            continue
        if hits:
            found[lang] = hits
    return found


class _Scan:
    """Accumulates language and leak hits over the units (lines or texts) of one scan."""

    def __init__(self, policy: LanguagePolicy) -> None:
        self.policy = policy
        self.lang_hits: dict[str, dict[str, list]] = {}
        self.leak_ids: set[str] = set()
        self.leak_patterns: set[str] = set()
        self.leak_locations: list[str] = []
        self.accents = False

    def unit(self, text: str, path: str, kind: str, location: str) -> None:
        allowed, check_leaks, _ = self.policy.rule_for(path, kind)
        for lang, words in _markers(text, self.policy).items():
            if lang in allowed:
                continue
            entry = self.lang_hits.setdefault(lang, {"markers": set(), "locations": []})
            entry["markers"].update(words)
            entry["locations"].append(location)
            if lang == "es" and _ACCENTS.search(text):
                self.accents = True
            entry["allowed"] = allowed
        if check_leaks:
            for pid, rx in self.policy.leaks():
                if rx.search(text):
                    self.leak_ids.add(pid)
                    self.leak_patterns.add(rx.pattern)
                    self.leak_locations.append(location)

    def result(self) -> ToolResult:
        findings = []
        for lang, entry in sorted(self.lang_hits.items()):
            name = _LANGUAGE_NAMES.get(lang, lang)
            allowed = tuple(entry.get("allowed", ("en",)))
            message = (f"{name} content detected; the deliverable must be English."
                       if allowed == ("en",)
                       else f"{name} content detected; allowed here: {', '.join(allowed)}.")
            markers = sorted(entry["markers"])
            locations = [loc for loc in entry["locations"] if loc]
            evidence = f"markers={markers} accents={self.accents if lang == 'es' else False}"
            if locations:
                evidence += f" at {locations}"
            findings.append(finding(Severity.MAJOR, "language", message,
                                    location=locations[0] if locations else "",
                                    evidence=evidence, source="lang_scan",
                                    rubric_id="language_leak", impact=_impact()))
        if self.leak_ids:
            locations = [loc for loc in self.leak_locations if loc]
            evidence = f"patterns={sorted(self.leak_patterns)} ids={sorted(self.leak_ids)}"
            if locations:
                evidence += f" at {locations}"
            findings.append(finding(Severity.BLOCKER, "session-leak",
                                    "AI-session leak detected; scrub before any commit / PR.",
                                    location=locations[0] if locations else "",
                                    evidence=evidence, source="lang_scan",
                                    rubric_id="language_leak", impact=_impact()))
        spanish = sorted(self.lang_hits.get("es", {}).get("markers", set()))
        return ToolResult(tool="lang_scan", findings=findings, data={
            "spanish_markers": spanish, "has_accents": self.accents,
            "leaks": sorted(self.leak_patterns),
            "languages": sorted(self.lang_hits),
            "locations": sorted({loc for e in self.lang_hits.values() for loc in e["locations"]}
                                | set(self.leak_locations))})


def _impact() -> str:
    from adra import rubric

    return rubric.get("language_leak").impact


def scan_language(text: str, policy: LanguagePolicy | None = None, *, kind: str = "doc",
                  path: str = "", location: str = "") -> ToolResult:
    """Scan one whole text (a draft, a PR body, a commit message) of artifact ``kind``.

    Returns:
        A :class:`~adra.state.ToolResult` with a MAJOR finding for content in a language
        the policy does not allow there and a BLOCKER finding for any AI-session leak.
    """
    scan = _Scan(policy or _active_policy())
    scan.unit(text or "", path, kind, location)
    return scan.result()


def scan_diff(diff: str, policy: LanguagePolicy | None = None) -> ToolResult:
    """Scan only the ADDED lines of a unified diff; each offending line is located as
    ``path:line`` (new-file line numbers), or ``diff:N`` (line N of the diff text) when the
    diff carries no file header."""
    scan = _Scan(policy or _active_policy())
    path: str | None = None
    new_line = 0
    for number, raw in enumerate((diff or "").splitlines(), start=1):
        if raw.startswith(("+++ b/", "+++ /dev/null")):
            path = None if raw.startswith("+++ /dev/null") else raw[6:].strip()
            new_line = 1
            continue
        if raw.startswith(("--- a/", "--- /dev/null")) or raw.startswith(_META):
            continue
        if match := _HUNK.match(raw):
            new_line = int(match.group(2))
            continue
        if raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            content = raw[1:]
            location = f"{path}:{new_line}" if path else f"diff:{number}"
            kind = classify_kind(path or "", content, scan.policy)
            scan.unit(content, path or "", kind, location)
            new_line += 1
        elif raw.startswith("-"):
            continue
        else:
            new_line += 1
    return scan.result()
