"""Page sets and the wiki publisher (improvement I-22).

A run of ``experiment`` or ``document`` proposes a :class:`PageSet` (a parent page, version
pages, a synthesis page and assets). It never publishes it: a caller plans and publishes,
behind its own gate.

- :meth:`WikiPublisher.plan` is **read-only**: it reads the target and returns a
  :class:`PublishPlan` (each page, asset and ordering-file action, the ordering changes, and
  the target's version at reading time).
- :meth:`WikiPublisher.publish` applies one plan (a gated write) and refuses with
  :class:`PublishConflict` when the target changed since the plan was made.

Ordering rules (the wiki's ``.order`` files, one entry per line: the page file name without
``.md``):

- entries are only **added**, at the end; an existing entry is never reordered or removed,
  whether the set owns the page or not;
- a re-publish updates the set's own pages only (the parent, the version pages it carries,
  the synthesis, its assets); other pages in the same folder are untouched;
- asset names are unique: every asset name starts with ``<root>-`` and appears once;
- a wiki without an ordering file gets one only for the folder the set owns (``<root>/``);
  the folder that holds the parent page is appended to only when it already has one.

Layout: the parent page is ``<root>.md``; the version pages and the synthesis live in the
folder ``<root>/`` (``v01.md``, ``v02.md``, ..., ``synthesis.md``); assets go to the wiki's
``.attachments/`` folder. The two publishers are :class:`LocalFilesystemPublisher` (a
folder on disk) and :class:`AzureDevOpsWikiPublisher` (a Git-backed Azure DevOps wiki,
published as one Git push).
"""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from adra.connectors.base import ConnectorUnavailable

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.%-]*$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Page(_Model):
    """One wiki page: a path relative to the wiki root (POSIX, ``.md``)."""

    path: str
    title: str
    kind: Literal["parent", "version", "synthesis"]
    content: str


class Asset(_Model):
    """One attachment; ``encoding`` says how ``content`` is stored (text or base64)."""

    name: str
    title: str = ""
    media_type: str = "text/plain"
    content: str
    encoding: Literal["text", "base64"] = "text"

    def data(self) -> bytes:
        return base64.b64decode(self.content) if self.encoding == "base64" \
            else self.content.encode("utf-8")


def _safe_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (bool(parts) and not path.startswith("/") and "\\" not in path
            and all(_SAFE_SEGMENT.match(p) for p in parts) and path.endswith(".md"))


class PageSet(_Model):
    """The pages and assets one run proposes, all under ``root``."""

    root: str
    title: str
    parent: Page
    versions: list[Page] = Field(default_factory=list)
    synthesis: Page | None = None
    assets: list[Asset] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> PageSet:
        if not _SAFE_SEGMENT.match(self.root):
            raise ValueError(f"unsafe page set root {self.root!r}")
        if self.parent.path != f"{self.root}.md" or self.parent.kind != "parent":
            raise ValueError(f"the parent page must be {self.root}.md (kind parent)")
        for page in self.pages()[1:]:
            if not (_safe_path(page.path) and page.path.startswith(f"{self.root}/")
                    and page.path.count("/") == 1):
                raise ValueError(f"page {page.path!r} must be a file in the folder {self.root}/")
        names = [a.name for a in self.assets]
        if len(set(names)) != len(names):
            raise ValueError(f"asset names must be unique: {names}")
        for name in names:
            if not (name.startswith(f"{self.root}-") and _SAFE_SEGMENT.match(name)):
                raise ValueError(f"asset {name!r} must be a plain name starting with "
                                 f"{self.root}-")
        return self

    def pages(self) -> list[Page]:
        return [self.parent, *self.versions, *([self.synthesis] if self.synthesis else [])]

    def folder_entries(self) -> list[str]:
        """The entries the set owns in its folder's ordering file, in order."""
        return [PurePosixPath(p.path).stem for p in (*self.versions,
                                                      *([self.synthesis] if self.synthesis
                                                        else []))]


class PublishAction(_Model):
    action: Literal["create", "update", "unchanged"]
    kind: Literal["page", "asset", "order"]
    path: str
    title: str = ""
    web_url: str = ""


class OrderChange(_Model):
    """An ordering-file change: ``after`` always starts with ``before`` (only additions)."""

    folder: str
    created: bool
    before: list[str]
    after: list[str]
    added: list[str]


class PublishPlan(_Model):
    id: str
    publisher: str
    target: str
    page_set: PageSet
    actions: list[PublishAction]
    order: list[OrderChange] = Field(default_factory=list)
    base_version: str = ""
    created_at: AwareDatetime


class PublishResult(_Model):
    plan_id: str
    publisher: str
    target: str
    written: list[PublishAction]
    order: list[OrderChange] = Field(default_factory=list)
    commit: str = ""
    published_at: AwareDatetime


class PublishConflict(RuntimeError):
    """The target changed between ``plan`` and ``publish``; plan again."""


@runtime_checkable
class WikiPublisher(Protocol):
    """``plan`` reads only; ``publish`` (a gated write, listed in WRITE_OPERATIONS) applies
    one plan."""

    name: str

    def plan(self, page_set: PageSet) -> PublishPlan: ...
    def publish(self, plan: PublishPlan) -> PublishResult: ...


def _now() -> datetime:
    from adra.events import utc_now

    return utc_now()


def _order_lines(text: str | None) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def _order_text(entries: list[str]) -> str:
    return "".join(f"{e}\n" for e in entries)


def _plan_id(page_set: PageSet, base: str) -> str:
    digest = hashlib.sha256((page_set.model_dump_json() + base).encode()).hexdigest()
    return f"plan-{digest[:10]}"


def compute_plan(page_set: PageSet, read: Any, *, publisher: str, target: str,
                 base_version: str, web_url: Any = None) -> PublishPlan:
    """The plan for ``page_set`` given ``read(path) -> str | bytes | None`` over the target
    (``None`` for a missing file). Pure: it calls ``read`` only."""
    actions: list[PublishAction] = []
    url = web_url or (lambda path: "")
    for page in page_set.pages():
        current = read(page.path)
        current = current.decode("utf-8") if isinstance(current, bytes) else current
        action = ("create" if current is None else
                  "unchanged" if current == page.content else "update")
        actions.append(PublishAction(action=action, kind="page", path=page.path,
                                     title=page.title, web_url=url(page.path)))
    for asset in page_set.assets:
        path = f".attachments/{asset.name}"
        current = read(path)
        if isinstance(current, str):
            current = current.encode("utf-8")
        action = ("create" if current is None else
                  "unchanged" if current == asset.data() else "update")
        actions.append(PublishAction(action=action, kind="asset", path=path, title=asset.title,
                                     web_url=url(path)))
    order: list[OrderChange] = []
    parent_folder = ""  # the parent page <root>.md sits in the wiki root
    for folder, wanted, may_create in ((parent_folder, [page_set.root], False),
                                       (page_set.root, page_set.folder_entries(), True)):
        path = f"{folder}/.order" if folder else ".order"
        text = read(path)
        text = text.decode("utf-8") if isinstance(text, bytes) else text
        if text is None and not may_create:
            continue
        before = _order_lines(text)
        added = [e for e in wanted if e not in before]
        if not added:
            continue
        order.append(OrderChange(folder=folder, created=text is None, before=before,
                                 after=[*before, *added], added=added))
        actions.append(PublishAction(action="create" if text is None else "update",
                                     kind="order", path=path))
    return PublishPlan(id=_plan_id(page_set, base_version), publisher=publisher, target=target,
                       page_set=page_set, actions=actions, order=order,
                       base_version=base_version, created_at=_now())


def _content_of(plan: PublishPlan, action: PublishAction) -> bytes:
    ps = plan.page_set
    if action.kind == "page":
        return next(p.content for p in ps.pages() if p.path == action.path).encode("utf-8")
    if action.kind == "asset":
        name = action.path.split("/", 1)[1]
        return next(a.data() for a in ps.assets if a.name == name)
    folder = action.path[:-len("/.order")] if action.path != ".order" else ""
    change = next(o for o in plan.order if o.folder == folder)
    return _order_text(change.after).encode("utf-8")


class LocalFilesystemPublisher:
    """Publish a page set into a wiki folder on disk."""

    name = "local"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _read(self, rel: str) -> bytes | None:
        path = self.root / rel
        return path.read_bytes() if path.is_file() else None

    def _version(self, page_set: PageSet) -> str:
        """A digest of every file the plan reads (pages, assets, ordering files)."""
        rels = [p.path for p in page_set.pages()]
        rels += [f".attachments/{a.name}" for a in page_set.assets]
        rels += [".order", f"{page_set.root}/.order"]
        h = hashlib.sha256()
        for rel in rels:
            data = self._read(rel)
            h.update(rel.encode() + b"\x00" + (data if data is not None else b"\x01missing"))
        return h.hexdigest()[:16]

    def _url(self, rel: str) -> str:
        return (self.root / rel).resolve().as_uri()

    def plan(self, page_set: PageSet) -> PublishPlan:
        return compute_plan(page_set, self._read, publisher=self.name, target=self.root.name,
                            base_version=self._version(page_set), web_url=self._url)

    def publish(self, plan: PublishPlan) -> PublishResult:
        if self._version(plan.page_set) != plan.base_version:
            raise PublishConflict(f"the wiki folder changed since plan {plan.id}; plan again")
        written = []
        for action in plan.actions:
            if action.action == "unchanged":
                continue
            path = self.root / action.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_content_of(plan, action))
            written.append(action.model_copy(update={"web_url": self._url(action.path)}))
        return PublishResult(plan_id=plan.id, publisher=self.name, target=plan.target,
                             written=written, order=plan.order, published_at=_now())


class AzureDevOpsWikiPublisher:
    """Publish a page set into a Git-backed Azure DevOps wiki (project or code wiki), as one
    Git push.

    The wiki is read first with Wikis - Get (``GET .../wiki/wikis/{wiki}``, Azure DevOps REST
    7.1, read 2026-12-18), whose documented ``WikiV2`` fields give the backing Git repository
    (``repositoryId``), the published branch (``versions[0].version``) and, for a code wiki,
    the folder shown as the wiki (``mappedPath``); nothing about them is assumed. Layout
    (wiki file structure and publish-a-repository pages, Microsoft Learn): pages are ``.md``
    files, a hyphen in a file name stands for a space in the title, each folder may have a
    ``.order`` file listing page names without ``.md`` one per line (a page it does not list
    comes after the listed ones, alphabetically), attachments live in ``.attachments``.

    ``plan`` reads the branch head (``GET .../refs?filter=heads/<branch>``) and each file at
    that commit (``GET .../items?path=&versionDescriptor.version=<commit>&includeContent=
    true``); ``publish`` is one ``POST .../pushes`` (Pushes - Create: ``refUpdates`` with
    ``oldObjectId``, changes ``add`` or ``edit`` with content ``rawtext`` or
    ``base64encoded``) whose ``oldObjectId`` is the planned head, so a concurrent change
    makes the push fail instead of overwriting it. The browser URL of a published page comes
    from ``GET .../wiki/wikis/{wiki}/pages?path=`` (``remoteUrl``). ``branch`` overrides the
    published version only when a caller names one.
    """

    name = "azure_devops_wiki"

    def __init__(self, organization: str, project: str, token: str | None = None, *,
                 wiki: str | None = None, branch: str | None = None, bearer: bool = False,
                 base_url: str | None = None, allow_external: bool = False,
                 credentials: Any = None, sleep: Any = None, retry: Any = None) -> None:
        from adra.connectors.azure_devops import AzureDevOpsRepo

        self.wiki = wiki or f"{project}.wiki"
        self.branch = branch
        self.mapped_path = ""
        self._resolved = False
        self.allow_external = allow_external
        self._repo = AzureDevOpsRepo(organization, project, self.wiki, token, bearer=bearer,
                                     base_url=base_url, allow_external=allow_external,
                                     credentials=credentials, sleep=sleep, retry=retry)

    def _resolve(self) -> None:
        """Read the wiki's backing repository, published branch and mapped folder (Wikis - Get)."""
        if self._resolved:
            return
        body = self._repo._get(f"{self._repo._proj()}/wiki/wikis/{self.wiki}")
        if not isinstance(body, dict):
            raise ConnectorUnavailable(f"azure_devops wiki {self.wiki}: unreadable wiki description")
        if body.get("repositoryId"):
            self._repo.repo = str(body["repositoryId"])
        if self.branch is None:
            versions = body.get("versions") or []
            version = versions[0].get("version") if versions and isinstance(versions[0], dict) else None
            if not version:
                raise ConnectorUnavailable(
                    f"azure_devops wiki {self.wiki}: no published version (Wikis - Get lists none)")
            self.branch = str(version)
        self.mapped_path = str(body.get("mappedPath") or "").strip("/")
        self._resolved = True

    def _repo_path(self, rel: str) -> str:
        """The repository path of a wiki-relative path (under the mapped folder of a code wiki)."""
        return "/" + (f"{self.mapped_path}/" if self.mapped_path else "") + rel

    # the HTTP client is the inner adapter's (tests rewire it here)
    @property
    def _client(self) -> Any:
        return self._repo._client

    @_client.setter
    def _client(self, value: Any) -> None:
        self._repo._client = value

    def _head(self) -> str:
        self._resolve()
        body = self._repo._get(f"{self._repo._git()}/refs", {"filter": f"heads/{self.branch}"})
        for ref in body.get("value", []):
            if ref.get("name") == f"refs/heads/{self.branch}":
                return str(ref.get("objectId", ""))
        raise ConnectorUnavailable(f"azure_devops wiki {self.wiki}: no branch {self.branch}")

    def _reader(self, commit: str) -> Any:
        from adra.connectors.base import ProviderHTTPError

        def read(rel: str) -> bytes | None:
            try:
                body = self._repo._get(f"{self._repo._git()}/items", {
                    "path": self._repo_path(rel), "versionDescriptor.version": commit,
                    "versionDescriptor.versionType": "commit", "includeContent": "true",
                    "$format": "json"})
            except ProviderHTTPError as exc:
                if exc.status_code == 404:
                    return None
                raise
            content = body.get("content") if isinstance(body, dict) else None
            return None if content is None else content.encode("utf-8")
        return read

    def plan(self, page_set: PageSet) -> PublishPlan:
        self._repo._need_credential("wiki plan")
        head = self._head()
        return compute_plan(page_set, self._reader(head), publisher=self.name,
                            target=f"{self._repo.organization}/{self._repo.project}/{self.wiki}",
                            base_version=head)

    def publish(self, plan: PublishPlan) -> PublishResult:
        self._repo._require_write("publish")
        self._resolve()
        changes = []
        for action in plan.actions:
            if action.action == "unchanged":
                continue
            data = _content_of(plan, action)
            if action.kind == "asset":
                content = {"content": base64.b64encode(data).decode("ascii"),
                           "contentType": "base64encoded"}
            else:
                content = {"content": data.decode("utf-8"), "contentType": "rawtext"}
            changes.append({"changeType": "add" if action.action == "create" else "edit",
                            "item": {"path": self._repo_path(action.path)}, "newContent": content})
        body = {"refUpdates": [{"name": f"refs/heads/{self.branch}",
                                "oldObjectId": plan.base_version}],
                "commits": [{"comment": f"Publish {plan.page_set.title} ({plan.id})",
                             "changes": changes}]}
        r = self._repo.transport.request("POST", f"{self._repo._git()}/pushes",
                                         params=self._repo._v(), json=body)
        pushed = r.json() if r.content else {}
        commit = ((pushed.get("commits") or [{}])[0]).get("commitId", "")
        written = []
        for action in plan.actions:
            if action.action == "unchanged":
                continue
            url = self._page_url(action.path) if action.kind == "page" else ""
            written.append(action.model_copy(update={"web_url": url}))
        return PublishResult(plan_id=plan.id, publisher=self.name, target=plan.target,
                             written=written, order=plan.order, commit=commit,
                             published_at=_now())

    def _page_url(self, rel: str) -> str:
        wiki_path = "/" + rel[:-3].replace("-", " ").replace("%2D", "-")
        try:
            body = self._repo._get(f"{self._repo._proj()}/wiki/wikis/{self.wiki}/pages",
                                   {"path": wiki_path})
        except Exception:  # noqa: BLE001 - the page is published; the URL is a convenience
            return ""
        return str(body.get("remoteUrl") or "") if isinstance(body, dict) else ""


# --- page sets from runs ---------------------------------------------------------------------


def page_set_of(store: Any, run_id: str) -> PageSet:
    """The page set a run proposed (``run.decided.page_set``); ``KeyError`` when none."""
    for ev in store.open(run_id).snapshot():
        if ev.type == "run.decided" and ev.payload.page_set is not None:
            return ev.payload.page_set
    raise KeyError(f"run {run_id!r} proposed no page set")


def plan_summary(plan: PublishPlan) -> str:
    """A plain-text view of a plan (what the CLI prints before publishing)."""
    lines = [f"plan {plan.id} ({plan.publisher} into {plan.target}, base {plan.base_version})"]
    lines += [f"  {a.action:9} {a.kind:5} {a.path}" for a in plan.actions]
    for o in plan.order:
        where = o.folder or "(wiki root)"
        lines.append(f"  order {where}: {'create' if o.created else 'append'} {o.added}; "
                     f"after = {o.after}")
    return "\n".join(lines)


__all__ = ["Asset", "AzureDevOpsWikiPublisher", "LocalFilesystemPublisher", "OrderChange",
           "Page", "PageSet", "PublishAction", "PublishConflict", "PublishPlan",
           "PublishResult", "WikiPublisher", "compute_plan", "page_set_of", "plan_summary"]
