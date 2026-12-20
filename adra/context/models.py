"""The ``adra-context`` contract, version 1.1.0.

Typed models of context assembly for rule selection:

- :class:`RuleUnit`: one unit of guidance (a memory fact, a rules file section, an ADR, an
  incident, ...) with its scope over five dimensions and the ``pinned`` flag of a hard rule.
- :class:`ContextQuery`: what a task asks for: its text, its scope fields, the action
  classes it may take, and the token budget.
- :class:`ContextSelection`: the answer: the mandatory set from the scope decision table,
  the ranked candidates with the score and rank of every component, the units selected
  within the budget with their tokens, the units dropped for budget, the method record and
  the token estimator that produced the numbers.
- The corpus file layout: :class:`ContextTask` (one evaluation task with its ground truth)
  and :class:`CorpusManifest` (version, seed, counts and hashes).

Version 1.1.0 adds, all optional: the ``conformal`` method with :class:`ConformalParams`; on
a selection the :class:`ConformalRecord` (alpha, calibration size, the threshold lambda-hat,
the weighting), the :class:`PreflightRecord` of the budget preflight and the
:class:`CompressedUnit` list; on a manifest the ``plan_gate`` scenario file and its counts.
Every 1.0.0 document still validates: the ``contract`` field of a selection and a manifest
accepts both versions.

The statement line of a compressed unit is declared here, once: the rule id, a colon and a
space, then the unit's title (:data:`STATEMENT_LINE`); the full text stays available by
the rule id.

Every model is frozen and refuses unknown fields. :func:`context_schema` renders the JSON
Schema (draft 2020-12) that ``scripts/export_context_schema.py`` writes to
``docs/contracts/adra-context.schema.json``. A new optional field is a minor version; a
removed or changed field a major version.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

CONTRACT_NAME = "adra-context"
CONTRACT_VERSION = "1.1.0"
CONTRACT = f"{CONTRACT_NAME} {CONTRACT_VERSION}"
ContractTag = Literal["adra-context 1.0.0", "adra-context 1.1.0"]
# The statement line of a compressed unit (contract 1.1.0).
STATEMENT_LINE = "{rule_id}: {title}"
SCHEMA_ID = ("https://github.com/fsantibanezleal/ADRA/blob/develop/docs/contracts/"
             "adra-context.schema.json")

SourceKind = Literal["memory_fact", "topic_page", "index_entry", "instruction_file",
                     "rules_file", "incident", "adr", "agent_definition", "rubric_item",
                     "convention", "wiki_page"]
ActionClass = Literal["read", "write", "deploy", "promote", "comment", "message"]
ReasonClass = Literal["scope_match", "lexical_trigger", "semantic_trigger", "sequence_rule",
                      "action_class"]
MethodName = Literal["scope_table", "static_set", "bm25", "hybrid", "conformal"]
HeaderMode = Literal["none", "metadata", "llm"]
ConformalBase = Literal["hybrid", "bm25", "scope_table", "static_set"]
Weighting = Literal["none", "recency", "window"]
PreflightOutcome = Literal["fits", "split_required", "compressed", "escalate"]
ThresholdKind = Literal["calibrated", "mandatory_only", "full_set_small_calibration",
                        "full_set_infeasible"]

SOURCE_KINDS: tuple[str, ...] = SourceKind.__args__  # type: ignore[attr-defined]
ACTION_CLASSES: tuple[str, ...] = ActionClass.__args__  # type: ignore[attr-defined]
REASON_CLASSES: tuple[str, ...] = ReasonClass.__args__  # type: ignore[attr-defined]
METHOD_NAMES: tuple[str, ...] = MethodName.__args__  # type: ignore[attr-defined]
SCOPE_DIMENSIONS: tuple[str, ...] = ("workspaces", "repositories", "task_types",
                                     "environments", "action_classes")

_ID = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
_DRIVE = re.compile(r"^[A-Za-z]:")


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleScope(_Frozen):
    """Where a rule applies. Each dimension is a list; an empty list means any value.

    ``repositories`` holds glob patterns matched with :func:`fnmatch.fnmatchcase`; the other
    dimensions hold exact values. ``action_classes`` holds when the task may take at least
    one of the listed actions.
    """

    workspaces: tuple[str, ...] = ()
    repositories: tuple[str, ...] = ()
    task_types: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()
    action_classes: tuple[ActionClass, ...] = ()

    def specified(self) -> tuple[str, ...]:
        """The dimensions this scope restricts (non-empty), in declaration order."""
        return tuple(d for d in SCOPE_DIMENSIONS if getattr(self, d))


class RuleUnit(_Frozen):
    """One unit of guidance with provenance and scope."""

    id: str = Field(pattern=_ID)
    source_kind: SourceKind
    path: str = Field(min_length=1, description="path relative to the corpus root")
    title: str
    body: str
    heading_trail: tuple[str, ...] = ()
    scope: RuleScope = RuleScope()
    pinned: bool = Field(default=False, description="a hard rule: always in the mandatory "
                                                    "set wherever its scope holds")
    created: datetime
    modified: datetime
    incident_id: str | None = Field(default=None, description="the incident the unit was "
                                                              "learned from, if any")

    @field_validator("path")
    @classmethod
    def _relative(cls, value: str) -> str:
        if value.startswith(("/", "\\")) or _DRIVE.match(value):
            raise ValueError("path must be relative to the corpus root")
        if ".." in re.split(r"[\\/]", value):
            raise ValueError("path must not leave the corpus root")
        return value

    @model_validator(mode="after")
    def _times(self) -> RuleUnit:
        if self.modified < self.created:
            raise ValueError("modified is earlier than created")
        return self


class ContextQuery(_Frozen):
    """A task asking for its applicable rules. A scope field left empty is unknown."""

    task: str
    workspace: str | None = None
    repository: str | None = None
    task_type: str | None = None
    environment: str | None = None
    action_classes: tuple[ActionClass, ...] = ()
    budget_tokens: int = Field(ge=0)


class ConformalParams(_Frozen):
    """Parameters of scope-gated conformal rule selection (ADR-0013).

    ``base`` is the scorer whose ranking the threshold cuts (any method of this contract
    but ``conformal``); ``alpha`` the target risk (the expected missed fraction of the
    applicable units); ``weighting`` how calibration tasks count: ``none`` (each task
    weighs 1), ``recency`` (weight ``2 ** (-age / half_life_days)``, a heuristic for drift)
    or ``window`` (only the tasks of the last ``window_days``). ``on_small_calibration``
    says what happens when the calibration set is too small for ``alpha``: the full
    candidate set, or a refusal.
    """

    base: ConformalBase = "hybrid"
    alpha: float = Field(default=0.1, gt=0, lt=1)
    weighting: Weighting = "none"
    half_life_days: float = Field(default=90.0, gt=0)
    window_days: float = Field(default=180.0, gt=0)
    on_small_calibration: Literal["full_set", "refuse"] = "full_set"


class MethodSpec(_Frozen):
    """The method a selection runs and its parameters.

    ``scope_table`` is the scope decision table with pinned rules on its own; ``static_set``
    the always-loaded static set (pinned units and instruction files, by location);
    ``bm25`` BM25 top-k over title and body; ``hybrid`` hybrid retrieval with reciprocal
    rank fusion, contextual headers and listwise reranking, each component switchable;
    ``conformal`` (1.1.0) scope-gated conformal rule selection over the ranking of
    ``conformal.base`` (the retrieval parameters below configure that base), with the budget
    preflight in place of the budget walk.
    ``scope_layer`` puts the scope table's mandatory set first and removes the units whose
    scope fails; ``k`` cuts the ranked candidates after the mandatory set (None: the budget
    alone decides; not used by ``conformal``).
    """

    name: MethodName = "hybrid"
    scope_layer: bool = True
    k: int | None = Field(default=None, ge=0)
    depth: int = Field(default=100, ge=1, description="candidates kept per component and "
                                                      "after fusion")
    bm25: bool = True
    dense: bool = True
    headers: HeaderMode = "metadata"
    rerank: bool = True
    rrf_k: int = Field(default=60, ge=1)
    bm25_k1: float = Field(default=1.5, ge=0)
    bm25_b: float = Field(default=0.75, ge=0, le=1)
    rerank_depth: int = Field(default=40, ge=1)
    rerank_window: int = Field(default=20, ge=2)
    rerank_step: int = Field(default=10, ge=1)
    rerank_on_invalid: Literal["repair", "reject"] = "repair"
    conformal: ConformalParams | None = Field(default=None, description=(
        "the parameters of the conformal method (1.1.0); filled with the defaults when the "
        "name is conformal"))

    @model_validator(mode="before")
    @classmethod
    def _conformal_defaults(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("name") == "conformal" \
                and data.get("conformal") is None:
            data = {**data, "conformal": ConformalParams()}
        return data

    @model_validator(mode="after")
    def _components(self) -> MethodSpec:
        hybrid = self.name == "hybrid" or (self.conformal is not None
                                           and self.conformal.base == "hybrid")
        if hybrid and not (self.bm25 or self.dense):
            raise ValueError("the hybrid method needs at least one of bm25 and dense")
        if self.rerank_step > self.rerank_window:
            raise ValueError("rerank_step must not exceed rerank_window")
        if self.name != "conformal" and self.conformal is not None:
            raise ValueError("conformal parameters apply only to the conformal method")
        if self.name == "conformal" and self.k is not None:
            raise ValueError("k does not apply to the conformal method: the threshold and "
                             "the budget preflight decide the set")
        return self


class ComponentScores(_Frozen):
    """Score and rank of one candidate in each component (None: not ranked by it)."""

    bm25_score: float | None = None
    bm25_rank: int | None = None
    dense_score: float | None = None
    dense_rank: int | None = None
    fused_score: float | None = None
    fused_rank: int | None = None
    rerank_rank: int | None = None


class RankedCandidate(_Frozen):
    """One ranked candidate outside the mandatory set."""

    rule_id: str
    method: str
    rank: int = Field(ge=1)
    score: float
    components: ComponentScores = ComponentScores()
    reason: str


class MandatoryUnit(_Frozen):
    """A pinned rule whose scope holds: always in the selection."""

    rule_id: str
    tokens: int = Field(ge=0)
    reason: str


class SelectedUnit(_Frozen):
    rule_id: str
    tokens: int = Field(ge=0)
    mandatory: bool
    rank: int | None = Field(default=None, description="rank among the candidates; None "
                                                       "for the mandatory set")
    reason: str


class DroppedUnit(_Frozen):
    rule_id: str
    tokens: int = Field(ge=0)
    rank: int = Field(ge=1)
    reason: Literal["budget"] = "budget"


class MethodRecord(_Frozen):
    """What ran: the method name, its parameters, and the state of every component
    (``on``, ``off``, ``metadata``, ``llm`` or ``omitted: <reason>``)."""

    name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    components: dict[str, str] = Field(default_factory=dict)
    omitted: tuple[str, ...] = ()


class EstimatorRecord(_Frozen):
    name: str
    method: str
    live: bool


class CorpusRef(_Frozen):
    name: str
    version: str
    sha256: str
    rules: int = Field(ge=0)


class ConformalRecord(_Frozen):
    """What a conformal selection calibrated and the threshold it used (1.1.0).

    ``lambda_hat`` is the score threshold: a candidate is in the set when its score is at
    least lambda-hat (ties included). ``None`` with ``kind`` ``full_set_*`` means the whole
    scope-gated candidate pool (the calibration set was too small for ``alpha``, or no
    threshold reached the target); ``None`` with ``kind`` ``mandatory_only`` means the
    mandatory set alone met the target on calibration. ``corrected_risk`` is the left side
    of the threshold rule at lambda-hat, ``empirical_risk`` the plain mean loss there.
    """

    alpha: float
    base: ConformalBase
    score: str = Field(description="the base score the threshold reads")
    weighting: Weighting
    half_life_days: float | None = None
    window_days: float | None = None
    reference_time: datetime | None = Field(default=None, description="the time the "
                                                                      "weights are taken at")
    n: int = Field(ge=0, description="calibration tasks")
    n_effective: float = Field(ge=0, description="(sum w)^2 / sum w^2")
    minimum_n: int = Field(ge=1, description="the smallest n for which the rule can meet "
                                             "alpha with uniform weights")
    lambda_hat: float | None
    kind: ThresholdKind
    corrected_risk: float | None = None
    empirical_risk: float | None = None
    loss: str = "missed fraction of the applicable units of a task (false negative rate)"
    loss_bound: float = 1.0
    tie_rule: str = ("every candidate whose score equals lambda-hat is in the set; the set "
                     "is ordered by score, then by rule id")
    empty_set: str = "a task with no applicable unit has loss 0 and counts in n"
    calibration: str = Field(description="where the calibration tasks came from")
    on_small_calibration: Literal["full_set", "refuse"] = "full_set"


class SplitOption(_Frozen):
    """One dimension the task could be split along: the value of each part (``*`` is any
    value no rule names), the tokens each part would need and whether every part fits."""

    dimension: str
    values: tuple[str, ...]
    tokens: tuple[int, ...]
    fits: bool


class PreflightRecord(_Frozen):
    """The budget preflight of a conformal selection (1.1.0, ADR-0014).

    Nothing is truncated. When the mandatory set plus the conformal set fit the budget the
    outcome is ``fits``; otherwise the selection fails closed with the first outcome of
    ``order`` that applies: ``split_required`` (the task must be split along the dimensions
    named), ``compressed`` (statement lines instead of full text, first for the candidates
    only, then for every unit) or ``escalate``. Every option's numbers are recorded.
    """

    outcome: PreflightOutcome
    order: tuple[str, ...] = ("fits", "split_required", "compressed", "escalate")
    budget_tokens: int = Field(ge=0)
    set_units: int = Field(ge=0, description="units in M plus the conformal set")
    set_tokens: int = Field(ge=0)
    mandatory_tokens: int = Field(ge=0)
    split: tuple[SplitOption, ...] = ()
    split_dimensions: tuple[str, ...] = ()
    compressed_candidates_tokens: int | None = None
    compressed_all_tokens: int | None = None
    compressed_scope: Literal["candidates", "all"] | None = None
    statement_line: str = STATEMENT_LINE
    reason: str


class CompressedUnit(_Frozen):
    """A unit delivered as its statement line; the full text is looked up by ``rule_id``."""

    rule_id: str
    text: str
    tokens: int = Field(ge=0)
    mandatory: bool


class ContextSelection(_Frozen):
    """The rules assembled for one query, with provenance and within the budget.

    ``status`` is ``fail_closed`` when the mandatory set alone exceeds the budget: the
    selection then holds the whole mandatory set (a pinned rule is never dropped) and no
    other unit, and ``reason`` says by how much the budget is short. For the ``conformal``
    method (1.1.0) ``status`` is ``fail_closed`` for every preflight outcome but ``fits``;
    ``selected`` holds the units delivered in full text and ``compressed`` those delivered
    as statement lines.
    """

    contract: ContractTag = "adra-context 1.1.0"
    query: ContextQuery
    status: Literal["selected", "fail_closed"]
    reason: str
    method: MethodRecord
    mandatory: tuple[MandatoryUnit, ...] = ()
    candidates: tuple[RankedCandidate, ...] = ()
    selected: tuple[SelectedUnit, ...] = ()
    dropped: tuple[DroppedUnit, ...] = ()
    budget_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    mandatory_tokens: int = Field(ge=0)
    estimator: EstimatorRecord
    corpus: CorpusRef | None = None
    conformal: ConformalRecord | None = None
    preflight: PreflightRecord | None = None
    compressed: tuple[CompressedUnit, ...] = ()


class ApplicableRule(_Frozen):
    """Ground truth: a rule that applies to a task, and why."""

    rule_id: str
    reason: ReasonClass


class ContextTask(_Frozen):
    """One evaluation task of a corpus, with its ground truth."""

    id: str = Field(pattern=_ID)
    query: ContextQuery
    applicable: tuple[ApplicableRule, ...]
    timestamp: datetime
    incident_group: str | None = None
    tags: tuple[str, ...] = ()
    distractors: tuple[str, ...] = Field(default=(), description="near-duplicate rules "
                                                                 "that do not apply")


class FileEntry(_Frozen):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    lines: int = Field(ge=0)


class CorpusCounts(_Frozen):
    rules: int = Field(ge=0)
    tasks: int = Field(ge=0)
    rules_by_kind: dict[str, int] = Field(default_factory=dict)
    pinned_rules: int = Field(default=0, ge=0)
    tasks_by_reason: dict[str, int] = Field(default_factory=dict)
    tasks_by_tag: dict[str, int] = Field(default_factory=dict)
    incident_groups: int = Field(default=0, ge=0)
    plan_gate_scenarios: int | None = Field(default=None, ge=0, description="1.1.0")
    plan_gate_by_family: dict[str, int] | None = None
    plan_gate_by_injected: dict[str, int] | None = None
    plan_gate_by_noise: dict[str, int] | None = Field(
        default=None, description="1.1.0: scripted calls per kind of plan-declaration noise")


class CorpusManifest(_Frozen):
    """The manifest of a corpus folder (``rules.jsonl``, ``tasks.jsonl``, ``manifest.json``
    and, from 1.1.0, the optional ``plan_gate.jsonl`` of plan-gate scenarios).

    ``sha256`` is the SHA-256 of the rules and tasks file hashes joined by a newline, rules
    first; the scenario file has its own hash in ``files`` and does not change it.
    """

    contract: ContractTag = "adra-context 1.1.0"
    name: str
    version: str
    description: str = ""
    seed: int
    generator: str
    split_cutoff: datetime | None = None
    counts: CorpusCounts
    files: dict[Literal["rules", "tasks", "plan_gate"], FileEntry]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def statement_line(rule: RuleUnit) -> str:
    """The statement line of ``rule`` (:data:`STATEMENT_LINE`)."""
    return STATEMENT_LINE.format(rule_id=rule.id, title=rule.title)


_DEFS: tuple[tuple[str, Any], ...] = (
    ("RuleUnit", RuleUnit),
    ("ContextQuery", ContextQuery),
    ("MethodSpec", MethodSpec),
    ("ContextSelection", ContextSelection),
    ("ContextTask", ContextTask),
    ("CorpusManifest", CorpusManifest),
    ("ConformalParams", ConformalParams),
    ("ConformalRecord", ConformalRecord),
    ("PreflightRecord", PreflightRecord),
    ("CompressedUnit", CompressedUnit),
)


def context_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) of the contract. The root validates one
    :class:`ContextSelection`; ``$defs`` holds every model of the contract."""
    template = "#/$defs/{model}"
    defs: dict[str, Any] = {}
    for name, model in _DEFS:
        sub = TypeAdapter(model).json_schema(ref_template=template)
        defs.update(sub.pop("$defs", {}))
        defs[name] = sub
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": CONTRACT_NAME,
        "description": (
            "ADRA context assembly (contract adra-context). The root validates one "
            "ContextSelection; $defs/RuleUnit, $defs/ContextQuery, $defs/ContextTask and "
            "$defs/CorpusManifest validate a rule unit, a query, one line of a corpus "
            "tasks file and a corpus manifest. Version 1.1.0 adds the conformal method "
            "($defs/ConformalParams), and on a selection the conformal record, the budget "
            "preflight record and the compressed units; every 1.0.0 document still "
            "validates."),
        "x-contract": {"name": CONTRACT_NAME, "version": CONTRACT_VERSION,
                       "owner": "adra/context/models.py"},
        "$ref": "#/$defs/ContextSelection",
        "$defs": dict(sorted(defs.items())),
    }


__all__ = [
    "ACTION_CLASSES",
    "CONTRACT",
    "CONTRACT_NAME",
    "CONTRACT_VERSION",
    "METHOD_NAMES",
    "REASON_CLASSES",
    "SCOPE_DIMENSIONS",
    "SOURCE_KINDS",
    "STATEMENT_LINE",
    "ApplicableRule",
    "ComponentScores",
    "CompressedUnit",
    "ConformalParams",
    "ConformalRecord",
    "ContextQuery",
    "ContextSelection",
    "ContextTask",
    "CorpusCounts",
    "CorpusManifest",
    "CorpusRef",
    "DroppedUnit",
    "EstimatorRecord",
    "FileEntry",
    "MandatoryUnit",
    "MethodRecord",
    "MethodSpec",
    "PreflightRecord",
    "RankedCandidate",
    "RuleScope",
    "RuleUnit",
    "SelectedUnit",
    "SplitOption",
    "context_schema",
    "statement_line",
]
