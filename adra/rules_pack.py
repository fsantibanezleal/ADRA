"""Rules packs (improvement I-09): a team's rubric, prompts, standards, language policy,
finding filters and playbooks, as data, outside the engine.

A pack is a directory::

    pack.yaml            name, version, description
    rubric/*.yaml        rubric items: override a built-in by id, `disabled: true`
                         removes one, a new semantic item adds one
    prompts/*.md         role prompts by name (critic, refute, judge, a skill name)
    standards/*.md       standards text appended to the critic's system prompt
    language.yaml        the language policy (adra.tools.lang_tools.LanguagePolicy)
    filters.yaml         finding filter rules (adra.filters)
    playbooks/*.yaml     declarative skills (adra.skills.playbook)
    README.md            optional, never read by the engine

Packs are merged in order and a later pack wins by id. Every effective item keeps its
provenance: ``built-in`` or the pack name and the file inside the pack. A pack never runs
code (YAML is read with the safe loader, no tag constructs an object, any file outside the
layout above is refused) and never holds a secret (a credential-shaped value refuses the
pack). An invalid pack is refused with its file and the first error, and the run does not
start. Packs are read when the settings are built (:class:`adra.config.Settings`), never
during a run; nothing here reads the process environment.

The JSON Schema of a pack (contract ``adra-rules-pack``) is generated from the models of
this module into ``docs/contracts/adra-rules-pack.schema.json`` by
``scripts/export_pack_schema.py`` (``--check`` fails when the file is stale). Its root
validates a pack directory read as one document (:func:`read_pack_document`); ``$defs``
holds the model of each file.
"""

from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from adra import rubric as rubric_mod
from adra.rubric import RubricItem
from adra.state import Severity
from adra.tools.lang_tools import LanguagePolicy

__all__ = [
    "PACK_CONTRACT_NAME",
    "PACK_CONTRACT_VERSION",
    "FilterRule",
    "Origin",
    "Pack",
    "PackError",
    "PlaybookError",
    "PlaybookSpec",
    "RuleSet",
    "SkillConflict",
    "builtin_rules",
    "load_pack",
    "load_packs",
    "pack_schema",
    "read_pack_document",
    "read_playbook_dir",
    "secret_patterns",
    "validate_playbook",
]

PACK_CONTRACT_NAME = "adra-rules-pack"
PACK_CONTRACT_VERSION = "1.0.0"
SCHEMA_ID = ("https://github.com/fsantibanezleal/ADRA/blob/develop/docs/contracts/"
             "adra-rules-pack.schema.json")

SeverityName = Literal["blocker", "major", "minor", "nit"]
_ID = r"^[a-z][a-z0-9_]*$"
_PACK_NAME = r"^[a-z0-9][a-z0-9_.-]*$"
_SEMVER = r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$"
_MAX_FILE_BYTES = 256 * 1024
_LAYOUT = (
    re.compile(r"^pack\.yaml$"), re.compile(r"^README\.md$"), re.compile(r"^language\.yaml$"),
    re.compile(r"^filters\.yaml$"), re.compile(r"^rubric/[^/]+\.ya?ml$"),
    re.compile(r"^prompts/[A-Za-z0-9_-]+\.md$"), re.compile(r"^standards/[^/]+\.md$"),
    re.compile(r"^playbooks/[^/]+\.ya?ml$"),
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("provider API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}")),
    ("source-control token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    ("chat token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("cloud access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("workspace token", re.compile(r"\bdapi[0-9a-f]{32}\b")),
    ("credential assignment", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|access[_-]?token)\s*[:=]\s*['\"]?"
        r"[A-Za-z0-9_\-+/]{20,}")),
)
# Deprecated alias (issue 54), kept for one minor release and removed in 0.10.0: use
# secret_patterns().
_SECRETS = _SECRET_PATTERNS


def secret_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """The credential-shaped value patterns a rules pack or a playbook is refused for, as
    ``(label, compiled pattern)`` pairs. An embedding application uses the same patterns to
    refuse a secret in its own configuration (a data binding, for example). The result is
    an immutable tuple of immutable pairs, so no caller can change what the engine checks."""
    return _SECRET_PATTERNS
TEMPLATE_FIELDS = ("skill", "decision", "summary", "intended_change", "findings", "filtered")
TEMPLATE_FIELD_RE = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")


class PackError(ValueError):
    """A rules pack (or playbook) that cannot be used: names the file and the first error."""

    def __init__(self, message: str, file: str | None = None) -> None:
        super().__init__(message)
        self.file = file


class PlaybookError(PackError):
    """A playbook refused at load (unknown tool, unknown rubric id, bad intake schema)."""


class SkillConflict(ValueError):
    """Two skills claim one name; the message names both origins."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackManifest(_Frozen):
    """``pack.yaml``: the pack's identity."""

    name: str = Field(pattern=_PACK_NAME)
    version: str = Field(pattern=_SEMVER)
    description: str = ""


class RubricItemSpec(_Frozen):
    """One rubric entry of a pack: an override of an existing id (only the fields given
    change), ``disabled: true`` (removes the item), or a new semantic item (all fields)."""

    id: str = Field(pattern=_ID)
    title: str | None = None
    severity: SeverityName | None = None
    category: str | None = None
    kind: Literal["deterministic", "semantic"] | None = None
    applies_to: tuple[str, ...] | None = None
    method: str | None = None
    incident: str | None = None
    impact: str | None = None
    disabled: bool = False


class RubricFile(_Frozen):
    """``rubric/*.yaml``."""

    items: tuple[RubricItemSpec, ...] = Field(min_length=1)


class FilterMatch(_Frozen):
    """What a filter rule matches; every given criterion must hold."""

    rubric_ids: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    text: str | None = None
    severities: tuple[SeverityName, ...] = ()

    @model_validator(mode="after")
    def _some(self) -> FilterMatch:
        if not (self.rubric_ids or self.paths or self.text or self.severities):
            raise ValueError("a filter match needs at least one criterion")
        if self.text is not None:
            re.compile(self.text)
        return self


class FilterRule(_Frozen):
    """One finding filter rule: drop a finding, or downgrade it ``to`` a severity, with a
    reason that the record and the report carry."""

    id: str = Field(pattern=_ID)
    match: FilterMatch
    action: Literal["drop", "downgrade"]
    to: SeverityName | None = None
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _target(self) -> FilterRule:
        if self.action == "downgrade" and self.to is None:
            raise ValueError("a downgrade rule needs `to`")
        if self.action == "drop" and self.to is not None:
            raise ValueError("a drop rule takes no `to`")
        return self


class FiltersFile(_Frozen):
    """``filters.yaml``."""

    rules: tuple[FilterRule, ...] = ()


class GroundStepSpec(_Frozen):
    """One grounding step of a playbook: a registered tool and its arguments (literals or
    ``$intake.<field>`` references)."""

    name: str = Field(pattern=_ID)
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class PlaybookSpec(_Frozen):
    """``playbooks/*.yaml``: a declarative skill (intake schema, grounding steps, rubric
    subset, prompt, artifact templates with ``{{field}}`` substitution)."""

    name: str = Field(pattern=_ID)
    version: str = Field(pattern=_SEMVER)
    description: str = ""
    intake: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    ground: tuple[GroundStepSpec, ...] = ()
    rubric: tuple[str, ...] = Field(min_length=1)
    prompt: str = Field(min_length=1)
    grounds_ci: bool = False
    artifacts: dict[str, str] = Field(min_length=1)

    @model_validator(mode="after")
    def _names(self) -> PlaybookSpec:
        for name in self.artifacts:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+\.(md|txt|json)", name):
                raise ValueError(f"artifact name {name!r} must be a plain .md, .txt or "
                                 ".json file name")
        steps = [s.name for s in self.ground]
        if len(steps) != len(set(steps)):
            raise ValueError("ground step names must be unique")
        return self


class PackDocument(_Frozen):
    """A whole pack read as one document (the root of the ``adra-rules-pack`` schema):
    rubric and playbook files keyed by their path inside the pack, prompts and standards
    keyed by name."""

    manifest: PackManifest
    rubric: dict[str, RubricFile] = Field(default_factory=dict)
    prompts: dict[str, str] = Field(default_factory=dict)
    standards: dict[str, str] = Field(default_factory=dict)
    language: LanguagePolicy | None = None
    filters: FiltersFile | None = None
    playbooks: dict[str, PlaybookSpec] = Field(default_factory=dict)


@dataclass(frozen=True)
class Origin:
    """Where an effective item comes from: ``built-in`` or a pack and a file in it."""

    pack: str
    file: str = ""

    def __str__(self) -> str:
        return self.pack if not self.file else f"{self.pack}:{self.file}"


BUILT_IN = Origin("built-in")


@dataclass(frozen=True)
class Pack:
    """One validated pack."""

    root: Path
    manifest: PackManifest
    rubric: tuple[tuple[str, RubricFile], ...] = ()
    prompts: tuple[tuple[str, str, str], ...] = ()
    standards: tuple[tuple[str, str, str], ...] = ()
    language: tuple[LanguagePolicy, str] | None = None
    filters: tuple[FiltersFile, str] | None = None
    playbooks: tuple[tuple[PlaybookSpec, str], ...] = ()


@dataclass(frozen=True)
class RuleSet:
    """The merged rules of a run: built-in rubric plus every pack, in order."""

    paths: tuple[str, ...] = ()
    packs: tuple[PackManifest, ...] = ()
    items: dict[str, RubricItem] = field(default_factory=dict)
    all_items: dict[str, RubricItem] = field(default_factory=dict)
    origins: dict[str, Origin] = field(default_factory=dict)
    disabled: dict[str, Origin] = field(default_factory=dict)
    prompts: dict[str, tuple[str, Origin]] = field(default_factory=dict)
    standards: tuple[tuple[str, str, Origin], ...] = ()
    language: LanguagePolicy = field(default_factory=LanguagePolicy)
    language_origins: tuple[Origin, ...] = ()
    filters: tuple[tuple[FilterRule, Origin], ...] = ()
    playbooks: tuple[tuple[PlaybookSpec, Origin], ...] = ()

    def get(self, item_id: str) -> RubricItem:
        return self.all_items[item_id]

    def find(self, item_id: str) -> RubricItem | None:
        return self.all_items.get(item_id)

    def for_skill(self, skill: str, kind: str | None = None) -> list[RubricItem]:
        out = [it for it in self.items.values() if not it.applies_to or skill in it.applies_to]
        return [it for it in out if kind is None or it.kind == kind]

    def prompt(self, name: str) -> str | None:
        entry = self.prompts.get(name)
        return entry[0] if entry is not None else None

    def provenance(self) -> dict[str, Any]:
        """What a run records about its rules: the packs and every item a pack supplied,
        with the pack name and the file inside the pack (never a machine path)."""
        items: list[dict[str, Any]] = []
        for item_id, origin in self.origins.items():
            if origin is BUILT_IN or origin.pack == "built-in":
                continue
            item = self.all_items[item_id]
            items.append({"kind": "rubric", "id": item_id, "origin": origin.pack,
                          "file": origin.file, "severity": item.severity.value})
        for item_id, origin in self.disabled.items():
            items.append({"kind": "rubric", "id": item_id, "origin": origin.pack,
                          "file": origin.file, "disabled": True})
        for name, (_, origin) in self.prompts.items():
            items.append({"kind": "prompt", "id": name, "origin": origin.pack,
                          "file": origin.file})
        for name, _, origin in self.standards:
            items.append({"kind": "standard", "id": name, "origin": origin.pack,
                          "file": origin.file})
        for origin in self.language_origins:
            items.append({"kind": "language", "id": origin.file, "origin": origin.pack,
                          "file": origin.file})
        for rule, origin in self.filters:
            items.append({"kind": "filter", "id": rule.id, "origin": origin.pack,
                          "file": origin.file, "action": rule.action})
        for spec, origin in self.playbooks:
            items.append({"kind": "playbook", "id": spec.name, "origin": origin.pack,
                          "file": origin.file})
        return {"contract": f"{PACK_CONTRACT_NAME} {PACK_CONTRACT_VERSION}",
                "packs": [{"name": p.name, "version": p.version, "description": p.description}
                          for p in self.packs],
                "built_in_rubric_items": sum(1 for o in self.origins.values()
                                             if o.pack == "built-in"),
                "items": items}


def builtin_rules() -> RuleSet:
    """The rule set without any pack (the built-in rubric and the default policy)."""
    items = {it.id: it for it in rubric_mod.RUBRIC}
    return RuleSet(items=dict(items), all_items=dict(items),
                   origins=dict.fromkeys(items, BUILT_IN))


# ---- reading a pack -----------------------------------------------------------------------


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(str(p) for p in err.get("loc", ())) or "(root)"
    return f"{loc}: {err.get('msg', 'invalid')}"


def _scan_secret(rel: str, text: str, root: Path) -> None:
    for label, rx in secret_patterns():
        if rx.search(text):
            raise PackError(f"rules pack {root.name}: {rel}: looks like it holds a secret "
                            f"({label}); a pack never holds a secret", rel)


def _yaml(rel: str, text: str, root: Path) -> Any:
    import yaml

    try:
        return yaml.load(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise PackError(f"rules pack {root.name}: {rel}: not plain YAML data ({first}); a "
                        "pack never constructs objects or runs code", rel) from exc


def _files(root: Path) -> list[tuple[str, Path]]:
    if not root.exists():
        raise PackError(f"rules pack path {root} does not exist")
    if not root.is_dir():
        raise PackError(f"rules pack path {root} is not a directory")
    base = root.resolve()
    out: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for dirname in dirnames:
            if (Path(dirpath) / dirname).is_symlink():
                raise PackError(f"rules pack {root.name}: a link inside the pack is refused")
        for filename in filenames:
            path = Path(dirpath) / filename
            rel = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.resolve().is_relative_to(base):
                raise PackError(f"rules pack {root.name}: {rel}: a link inside the pack is "
                                "refused", rel)
            if not any(rx.match(rel) for rx in _LAYOUT):
                raise PackError(f"rules pack {root.name}: {rel}: not part of the pack layout "
                                "(pack.yaml, rubric/*.yaml, prompts/*.md, standards/*.md, "
                                "language.yaml, filters.yaml, playbooks/*.yaml, README.md); a "
                                "pack holds data, never code", rel)
            if path.stat().st_size > _MAX_FILE_BYTES:
                raise PackError(f"rules pack {root.name}: {rel}: larger than "
                                f"{_MAX_FILE_BYTES} bytes", rel)
            out.append((rel, path))
    return sorted(out)


def read_pack_document(path: Path | str) -> dict[str, Any]:
    """Read a pack directory as one document (layout, link and secret checks applied; the
    values are not validated yet). Validate it against the schema, or with
    :func:`load_pack`."""
    root = Path(path)
    files = _files(root)
    if not any(rel == "pack.yaml" for rel, _ in files):
        raise PackError(f"rules pack {root.name}: pack.yaml is missing", "pack.yaml")
    doc: dict[str, Any] = {"manifest": None, "rubric": {}, "prompts": {}, "standards": {},
                           "language": None, "filters": None, "playbooks": {}}
    for rel, file_path in files:
        text = file_path.read_text(encoding="utf-8")
        _scan_secret(rel, text, root)
        if rel == "README.md":
            continue
        if rel.endswith(".md"):
            part = "prompts" if rel.startswith("prompts/") else "standards"
            doc[part][Path(rel).stem] = text
            continue
        data = _yaml(rel, text, root)
        if rel == "pack.yaml":
            doc["manifest"] = data
        elif rel == "language.yaml":
            doc["language"] = data if data is not None else {}
        elif rel == "filters.yaml":
            doc["filters"] = data if data is not None else {}
        elif rel.startswith("rubric/"):
            doc["rubric"][rel] = data
        else:
            doc["playbooks"][rel] = data
    return doc


def _validate(model: type[BaseModel], data: Any, rel: str, root: Path) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise PackError(f"rules pack {root.name}: {rel}: {_first_error(exc)}", rel) from exc


def load_pack(path: Path | str) -> Pack:
    """Read and validate one pack (refused with its file and the first error)."""
    root = Path(path)
    doc = read_pack_document(root)
    manifest = _validate(PackManifest, doc["manifest"], "pack.yaml", root)
    rubric = tuple((rel, _validate(RubricFile, data, rel, root))
                   for rel, data in doc["rubric"].items())
    prompts = tuple((name, text, f"prompts/{name}.md") for name, text in doc["prompts"].items())
    standards = tuple((name, text, f"standards/{name}.md")
                      for name, text in doc["standards"].items())
    language = None
    if doc["language"] is not None:
        language = (_validate(LanguagePolicy, doc["language"], "language.yaml", root),
                    "language.yaml")
    filters = None
    if doc["filters"] is not None:
        filters = (_validate(FiltersFile, doc["filters"], "filters.yaml", root), "filters.yaml")
    playbooks = tuple((_validate(PlaybookSpec, data, rel, root), rel)
                      for rel, data in doc["playbooks"].items())
    return Pack(root=root, manifest=manifest, rubric=rubric, prompts=prompts,
                standards=standards, language=language, filters=filters, playbooks=playbooks)


# ---- merging ------------------------------------------------------------------------------


def _apply_item(spec: RubricItemSpec, origin: Origin, items: dict[str, RubricItem],
                all_items: dict[str, RubricItem], origins: dict[str, Origin],
                disabled: dict[str, Origin]) -> None:
    where = f"rules pack {origin.pack}: {origin.file}"
    base = all_items.get(spec.id)
    if spec.disabled:
        if base is None:
            raise PackError(f"{where}: cannot disable unknown rubric id {spec.id!r}", origin.file)
        items.pop(spec.id, None)
        disabled[spec.id] = origin
        return
    changes = {k: v for k, v in spec.model_dump(exclude={"id", "disabled"}).items()
               if v is not None}
    if "severity" in changes:
        changes["severity"] = Severity(changes["severity"])
    if "applies_to" in changes:
        changes["applies_to"] = tuple(changes["applies_to"])
    if base is not None:
        if "kind" in changes and changes["kind"] != base.kind:
            raise PackError(f"{where}: cannot change the kind of rubric item {spec.id!r} "
                            f"({base.kind}); the code that settles it stays the same",
                            origin.file)
        item = dataclasses.replace(base, **changes)
    else:
        missing = [k for k in ("title", "severity", "category", "kind", "method", "impact")
                   if k not in changes]
        if missing:
            raise PackError(f"{where}: new rubric item {spec.id!r} needs {', '.join(missing)}",
                            origin.file)
        if changes["kind"] == "deterministic":
            raise PackError(f"{where}: new rubric item {spec.id!r} cannot be deterministic: "
                            "no engine tool checks it; add it as a semantic item", origin.file)
        item = RubricItem(id=spec.id, title=changes["title"], severity=changes["severity"],
                          category=changes["category"], kind=changes["kind"],
                          applies_to=changes.get("applies_to", ()), method=changes["method"],
                          incident=changes.get("incident", ""), impact=changes["impact"])
    all_items[spec.id] = item
    items[spec.id] = item
    origins[spec.id] = origin
    disabled.pop(spec.id, None)


def validate_playbook(spec: PlaybookSpec, label: str, rubric_ids: set[str] | frozenset[str]
                      ) -> None:
    """Refuse a playbook whose tools, arguments, rubric ids, intake schema or templates
    the engine does not know."""
    from adra.tools.registry import TOOLS

    for step in spec.ground:
        tool = TOOLS.get(step.tool)
        if tool is None:
            raise PlaybookError(f"{label}: unknown tool {step.tool!r} in ground step "
                                f"{step.name!r}; known tools: {', '.join(sorted(TOOLS))}", label)
        unknown = sorted(set(step.args) - set(tool.args))
        if unknown:
            raise PlaybookError(f"{label}: tool {step.tool!r} takes no argument "
                                f"{', '.join(unknown)}; it takes {', '.join(tool.args)}", label)
        missing = sorted(set(tool.required) - set(step.args))
        if missing:
            raise PlaybookError(f"{label}: tool {step.tool!r} needs {', '.join(missing)}",
                                label)
    for rid in spec.rubric:
        if rid not in rubric_ids:
            raise PlaybookError(f"{label}: unknown rubric id {rid!r}", label)
    try:
        import jsonschema

        jsonschema.Draft202012Validator.check_schema(spec.intake)
    except ImportError:  # pragma: no cover - jsonschema is a core dependency
        pass
    except Exception as exc:
        raise PlaybookError(f"{label}: the intake is not a valid JSON Schema: "
                            f"{str(exc).splitlines()[0]}", label) from exc
    for name, template in spec.artifacts.items():
        for field_name in TEMPLATE_FIELD_RE.findall(template):
            if field_name not in TEMPLATE_FIELDS:
                raise PlaybookError(f"{label}: artifact {name!r} uses unknown field "
                                    f"{{{{{field_name}}}}}; fields: {', '.join(TEMPLATE_FIELDS)}",
                                    label)


def read_playbook_dir(folder: Path | str, rubric_ids: set[str] | frozenset[str]
                      ) -> list[tuple[PlaybookSpec, Origin]]:
    """Read and validate the playbooks of a standalone directory (``*.yaml``), with the
    same safety checks as a pack (no code, no secret, no link)."""
    root = Path(folder)
    if not root.is_dir():
        raise PlaybookError(f"playbook directory {root} does not exist")
    out: list[tuple[PlaybookSpec, Origin]] = []
    for path in sorted(p for p in root.iterdir() if p.suffix in (".yaml", ".yml")):
        rel = path.name
        if path.is_symlink():
            raise PlaybookError(f"playbook directory {root.name}: {rel}: a link is refused", rel)
        text = path.read_text(encoding="utf-8")
        _scan_secret(rel, text, root)
        spec = _validate(PlaybookSpec, _yaml(rel, text, root), rel, root)
        validate_playbook(spec, f"playbook directory {root.name}: {rel}", rubric_ids)
        out.append((spec, Origin(root.name, rel)))
    return out


def load_packs(paths: list[Path | str] | tuple[Path | str, ...] = (),
               playbook_dirs: list[Path | str] | tuple[Path | str, ...] = ()) -> RuleSet:
    """Merge the built-in rules with every pack of ``paths``, in order (later wins), plus
    the playbooks of ``playbook_dirs``."""
    base = builtin_rules()
    items, all_items = dict(base.items), dict(base.all_items)
    origins, disabled = dict(base.origins), {}
    prompts: dict[str, tuple[str, Origin]] = {}
    standards: dict[str, tuple[str, str, Origin]] = {}
    language = LanguagePolicy()
    language_origins: list[Origin] = []
    filters: list[tuple[FilterRule, Origin]] = []
    playbooks: dict[str, tuple[PlaybookSpec, Origin]] = {}
    manifests: list[PackManifest] = []
    for path in paths:
        pack = load_pack(path)
        name = pack.manifest.name
        manifests.append(pack.manifest)
        for rel, rubric_file in pack.rubric:
            for spec in rubric_file.items:
                _apply_item(spec, Origin(name, rel), items, all_items, origins, disabled)
        for prompt_name, text, rel in pack.prompts:
            prompts[prompt_name] = (text, Origin(name, rel))
        for std_name, text, rel in pack.standards:
            standards[std_name] = (std_name, text, Origin(name, rel))
        if pack.language is not None:
            language = language.merged(pack.language[0])
            language_origins.append(Origin(name, pack.language[1]))
        if pack.filters is not None:
            filters.extend((rule, Origin(name, pack.filters[1]))
                           for rule in pack.filters[0].rules)
        for spec, rel in pack.playbooks:
            if spec.name in playbooks:
                other = playbooks[spec.name][1]
                raise SkillConflict(
                    f"skill {spec.name!r} is defined twice: playbook {other} and playbook "
                    f"{name}:{rel}")
            playbooks[spec.name] = (spec, Origin(name, rel))
    known = frozenset(all_items) - frozenset(disabled)
    for spec, origin in playbooks.values():
        validate_playbook(spec, f"rules pack {origin.pack}: {origin.file}", known)
    for folder in playbook_dirs:
        for spec, origin in read_playbook_dir(folder, known):
            if spec.name in playbooks:
                other = playbooks[spec.name][1]
                raise SkillConflict(f"skill {spec.name!r} is defined twice: playbook {other} "
                                    f"and playbook {origin}")
            playbooks[spec.name] = (spec, origin)
    return RuleSet(
        paths=tuple(str(Path(p).resolve()) for p in (*paths, *playbook_dirs)),
        packs=tuple(manifests),
        items=items, all_items=all_items, origins=origins, disabled=disabled,
        prompts=prompts, standards=tuple(standards.values()), language=language,
        language_origins=tuple(language_origins), filters=tuple(filters),
        playbooks=tuple(playbooks.values()))


def pack_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) of the ``adra-rules-pack`` contract."""
    template = "#/$defs/{model}"
    root = TypeAdapter(PackDocument).json_schema(ref_template=template)
    defs: dict[str, Any] = dict(root.pop("$defs", {}))
    defs["PackDocument"] = root
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": PACK_CONTRACT_NAME,
        "description": (
            "An ADRA rules pack read as one document (see adra.rules_pack.read_pack_document): "
            "the manifest (pack.yaml), rubric and playbook files keyed by their path in the "
            "pack, prompts and standards keyed by name, the language policy (language.yaml) "
            "and the finding filters (filters.yaml). $defs holds the model of each file."),
        "x-contract": {"name": PACK_CONTRACT_NAME, "version": PACK_CONTRACT_VERSION,
                       "owner": "adra/rules_pack.py"},
        "$ref": "#/$defs/PackDocument",
        "$defs": dict(sorted(defs.items())),
    }
