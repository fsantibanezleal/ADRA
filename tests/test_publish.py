"""I-22: page sets and the publisher. plan() is read-only; publish() writes only the pages
the set owns; ordering-file entries are added, never reordered or removed; a wiki without
an ordering file gets one only for the folder the set owns; asset names are unique."""

from __future__ import annotations

import base64
import json

import pytest

httpx = pytest.importorskip("httpx")

ROOT = "2026-12-17-settlement-check"


def _set(version: int = 1, *, synthesis: str = "# Synthesis\n\nrare\n", assets=None):
    from adra.publish import Asset, Page, PageSet

    tag = f"v{version:02d}"
    return PageSet(
        root=ROOT, title="Settlement check",
        parent=Page(path=f"{ROOT}.md", title="Settlement check", kind="parent",
                    content=f"# Settlement check\n\nlatest: {tag}\n"),
        versions=[Page(path=f"{ROOT}/{tag}.md", title=tag, kind="version",
                       content=f"# {tag}\n\nprobes\n")],
        synthesis=Page(path=f"{ROOT}/synthesis.md", title="Synthesis", kind="synthesis",
                       content=synthesis),
        assets=assets if assets is not None else [
            Asset(name=f"{ROOT}-{tag}-p01.csv", title="p01", media_type="text/csv",
                  content="status\nok\n")])


def _tree(root):
    if not root.exists():
        return {}
    return {str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_page_set_refuses_unsafe_paths_and_duplicate_or_foreign_asset_names() -> None:
    from pydantic import ValidationError

    from adra.publish import Asset, Page, PageSet

    parent = Page(path=f"{ROOT}.md", title="t", kind="parent", content="x")
    with pytest.raises(ValidationError):
        PageSet(root=ROOT, title="t", parent=parent,
                versions=[Page(path="../escape.md", title="e", kind="version", content="x")])
    with pytest.raises(ValidationError):
        PageSet(root=ROOT, title="t", parent=parent, assets=[
            Asset(name=f"{ROOT}-a.csv", title="a", media_type="text/csv", content="1"),
            Asset(name=f"{ROOT}-a.csv", title="b", media_type="text/csv", content="2")])
    with pytest.raises(ValidationError):
        PageSet(root=ROOT, title="t", parent=parent, assets=[
            Asset(name="shared.csv", title="a", media_type="text/csv", content="1")])
    with pytest.raises(ValidationError):
        PageSet(root=ROOT, title="t", parent=Page(path="other.md", title="t", kind="parent",
                                                  content="x"))


def test_plan_is_read_only_and_creates_an_ordering_file_only_for_the_owned_folder(tmp_path):
    from adra.publish import LocalFilesystemPublisher

    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "Home.md").write_text("# Home\n", encoding="utf-8")
    before = _tree(wiki)
    publisher = LocalFilesystemPublisher(wiki)
    plan = publisher.plan(_set())
    assert _tree(wiki) == before                                  # read-only
    assert {(a.action, a.kind, a.path) for a in plan.actions} == {
        ("create", "page", f"{ROOT}.md"), ("create", "page", f"{ROOT}/v01.md"),
        ("create", "page", f"{ROOT}/synthesis.md"),
        ("create", "asset", f".attachments/{ROOT}-v01-p01.csv"),
        ("create", "order", f"{ROOT}/.order")}
    assert [(o.folder, o.created, o.after) for o in plan.order] == [
        (ROOT, True, ["v01", "synthesis"])]
    result = publisher.publish(plan)
    tree = _tree(wiki)
    assert ".order" not in tree                                   # the wiki root had none
    assert tree[f"{ROOT}/.order"].decode() == "v01\nsynthesis\n"
    assert tree[f".attachments/{ROOT}-v01-p01.csv"] == b"status\nok\n"
    assert result.plan_id == plan.id and len(result.written) == len(plan.actions)
    assert all(w.web_url.startswith("file:") for w in result.written)


def test_an_existing_ordering_file_gets_the_entry_appended_and_keeps_its_order(tmp_path):
    from adra.publish import LocalFilesystemPublisher

    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / ".order").write_text("Home\nZeta\nAlpha\nGone-page\n", encoding="utf-8")
    publisher = LocalFilesystemPublisher(wiki)
    plan = publisher.plan(_set())
    root_change = next(o for o in plan.order if o.folder == "")
    assert root_change.after == ["Home", "Zeta", "Alpha", "Gone-page", ROOT]
    assert root_change.added == [ROOT] and not root_change.created
    publisher.publish(plan)
    assert (wiki / ".order").read_text(encoding="utf-8") == (
        "Home\nZeta\nAlpha\nGone-page\n" + ROOT + "\n")


def test_a_republish_updates_owned_pages_only_and_never_reorders(tmp_path):
    from adra.publish import LocalFilesystemPublisher

    wiki = tmp_path / "wiki"
    wiki.mkdir()
    publisher = LocalFilesystemPublisher(wiki)
    publisher.publish(publisher.plan(_set(1)))
    # a person adds a page of their own and puts it first in the folder's ordering file
    (wiki / ROOT / "notes.md").write_text("# notes by hand\n", encoding="utf-8")
    (wiki / ROOT / ".order").write_text("notes\nv01\nsynthesis\n", encoding="utf-8")
    v01 = (wiki / ROOT / "v01.md").read_bytes()
    plan = publisher.plan(_set(2, synthesis="# Synthesis\n\nstill rare\n"))
    actions = {a.path: a.action for a in plan.actions}
    assert actions[f"{ROOT}/v02.md"] == "create"
    assert actions[f"{ROOT}/synthesis.md"] == "update"
    assert actions[f"{ROOT}.md"] == "update"
    assert f"{ROOT}/v01.md" not in actions and f"{ROOT}/notes.md" not in actions
    folder = next(o for o in plan.order if o.folder == ROOT)
    assert folder.before == ["notes", "v01", "synthesis"]
    assert folder.after[:3] == folder.before and folder.added == ["v02"]
    publisher.publish(plan)
    assert (wiki / ROOT / "v01.md").read_bytes() == v01
    assert (wiki / ROOT / "notes.md").read_text(encoding="utf-8") == "# notes by hand\n"
    assert (wiki / ROOT / ".order").read_text(encoding="utf-8") == "notes\nv01\nsynthesis\nv02\n"
    again = publisher.plan(_set(2, synthesis="# Synthesis\n\nstill rare\n"))
    assert {a.action for a in again.actions} == {"unchanged"} and not again.order


def test_publish_refuses_a_plan_whose_target_changed(tmp_path):
    from adra.publish import LocalFilesystemPublisher, PublishConflict

    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / ".order").write_text("Home\n", encoding="utf-8")
    publisher = LocalFilesystemPublisher(wiki)
    plan = publisher.plan(_set())
    (wiki / ".order").write_text("Home\nSomeone-else\n", encoding="utf-8")
    with pytest.raises(PublishConflict):
        publisher.publish(plan)
    assert not (wiki / f"{ROOT}.md").exists()


def test_a_page_set_from_an_experiment_record_publishes(tmp_path):
    from _helpers import make_settings

    from adra.connectors.emulator import EmulatorData
    from adra.publish import LocalFilesystemPublisher, page_set_of
    from adra.run import RunStore, run_skill

    result = run_skill("experiment", {"slug": "settlement-check", "probes": [
        {"id": "p01", "sql": "SELECT status FROM payments_settlement"}]},
        settings=make_settings(tmp_path, data_provider=EmulatorData()))
    page_set = page_set_of(RunStore(tmp_path / "runs"), result.run_id)
    published = LocalFilesystemPublisher(tmp_path / "wiki").publish(
        LocalFilesystemPublisher(tmp_path / "wiki").plan(page_set))
    assert {w.path for w in published.written} >= {page_set.parent.path}


# --- Azure DevOps wiki (Git push) --------------------------------------------------------------

HEAD = "a" * 40
WIKI_REPO_ID = "11111111-2222-3333-4444-555555555555"
# Wikis - Get answers a WikiV2 (Microsoft Learn, Azure DevOps REST 7.1, wiki/wikis/get, read
# 2026-12-18): id, name, type, repositoryId, mappedPath, versions, projectId, url, remoteUrl.
PROJECT_WIKI = {"id": "99999999-0000-0000-0000-000000000001", "name": "example-project.wiki",
                "type": "projectWiki", "repositoryId": WIKI_REPO_ID, "mappedPath": "/",
                "versions": [{"version": "wikiMaster"}], "projectId": "p-1",
                "url": "https://dev.azure.com/example-org/p-1/_apis/wiki/wikis/x",
                "remoteUrl": "https://dev.azure.com/example-org/example-project/_wiki/wikis/x"}


def _ado_wiki(calls: list, existing: dict[str, str], *, allow_external=True, token="fake-pat",
              wiki_v2: dict | None = None):
    from adra.connectors.credentials import NoCredentialSource
    from adra.publish import AzureDevOpsWikiPublisher

    wiki_v2 = wiki_v2 or PROJECT_WIKI
    branch = (wiki_v2["versions"] or [{"version": ""}])[0]["version"]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path, params = request.url.path, request.url.params
        if path.endswith("/wiki/wikis/example-project.wiki"):
            return httpx.Response(200, json=wiki_v2)
        if path.endswith("/refs"):
            assert params.get("filter") == f"heads/{branch}"
            return httpx.Response(200, json={"count": 1, "value": [
                {"name": f"refs/heads/{branch}", "objectId": HEAD}]})
        if path.endswith("/items"):
            item = params.get("path", "")
            if item in existing:
                return httpx.Response(200, json={"path": item, "objectId": "o",
                                                 "content": existing[item]})
            return httpx.Response(404, json={"message": "not found"})
        if path.endswith("/pushes") and request.method == "POST":
            return httpx.Response(201, json={"pushId": 9, "commits": [{"commitId": "c" * 40}],
                                             "refUpdates": [{"name": f"refs/heads/{branch}",
                                                             "newObjectId": "c" * 40}]})
        if "/wiki/wikis/" in path and path.endswith("/pages"):
            return httpx.Response(200, json={"path": params.get("path"),
                                             "remoteUrl": "https://dev.azure.com/example-org/"
                                                          "example-project/_wiki/wikis/x/1"})
        return httpx.Response(404, json={"message": f"unhandled {path}"})

    kw = {"token": token} if token else {"credentials": NoCredentialSource()}
    pub = AzureDevOpsWikiPublisher("example-org", "example-project", allow_external=allow_external,
                                   sleep=lambda s: None, **kw)
    pub._client = httpx.Client(base_url="https://dev.azure.com", headers=pub._client.headers,
                               transport=httpx.MockTransport(handler))
    return pub


def test_ado_wiki_plan_reads_only_and_publish_is_one_push_that_appends_to_order() -> None:
    calls: list = []
    pub = _ado_wiki(calls, {"/.order": "Home\nZeta\n"})
    plan = pub.plan(_set())
    assert calls and all(r.method == "GET" for r in calls)
    assert plan.base_version == HEAD
    result = pub.publish(plan)
    pushes = [r for r in calls if r.method == "POST"]
    # the backing repository and the published branch come from Wikis - Get, never a guess
    assert len(pushes) == 1 and pushes[0].url.path.endswith(
        f"/git/repositories/{WIKI_REPO_ID}/pushes")
    body = json.loads(pushes[0].content)
    assert body["refUpdates"] == [{"name": "refs/heads/wikiMaster", "oldObjectId": HEAD}]
    changes = {c["item"]["path"]: c for c in body["commits"][0]["changes"]}
    assert changes["/.order"]["changeType"] == "edit"
    assert changes["/.order"]["newContent"] == {"content": f"Home\nZeta\n{ROOT}\n",
                                                "contentType": "rawtext"}
    assert changes[f"/{ROOT}/.order"]["changeType"] == "add"
    assert changes[f"/{ROOT}.md"]["changeType"] == "add"
    asset = changes[f"/.attachments/{ROOT}-v01-p01.csv"]
    assert asset["newContent"]["contentType"] == "base64encoded"
    assert base64.b64decode(asset["newContent"]["content"]) == b"status\nok\n"
    assert result.commit == "c" * 40


def test_ado_code_wiki_publishes_under_its_mapped_folder_on_its_branch() -> None:
    code_wiki = {**PROJECT_WIKI, "type": "codeWiki", "mappedPath": "/docs/wiki",
                 "versions": [{"version": "main"}]}
    calls: list = []
    pub = _ado_wiki(calls, {"/docs/wiki/.order": "Home\n"}, wiki_v2=code_wiki)
    plan = pub.plan(_set())
    # the existing ordering file was read at its mapped location, so it is appended to
    order = [a for a in plan.actions if a.path == ".order"]
    assert order and order[0].action == "update"
    pub.publish(plan)
    body = json.loads(next(r for r in calls if r.method == "POST").content)
    assert body["refUpdates"] == [{"name": "refs/heads/main", "oldObjectId": HEAD}]
    paths = {c["item"]["path"] for c in body["commits"][0]["changes"]}
    assert paths and all(p.startswith("/docs/wiki/") for p in paths), paths
    assert "/docs/wiki/.order" in paths and f"/docs/wiki/{ROOT}.md" in paths


def test_ado_wiki_without_a_published_version_is_unavailable() -> None:
    from adra.connectors.base import ConnectorUnavailable

    calls: list = []
    pub = _ado_wiki(calls, {}, wiki_v2={**PROJECT_WIKI, "versions": []})
    with pytest.raises(ConnectorUnavailable, match="no published version"):
        pub.plan(_set())
    assert not [r for r in calls if r.method != "GET"]


def test_ado_wiki_publish_is_gated_and_needs_a_credential() -> None:
    from adra.connectors.base import ConnectorUnavailable

    calls: list = []
    plan = _ado_wiki(calls, {}).plan(_set())
    with pytest.raises(PermissionError):
        _ado_wiki(calls, {}, allow_external=False).publish(plan)
    with pytest.raises(ConnectorUnavailable):
        _ado_wiki(calls, {}, token=None).plan(_set())
    assert not [r for r in calls if r.method != "GET"]


def test_publish_is_listed_as_a_write_and_the_protocol_has_plan_and_publish() -> None:
    from adra.connectors.base import is_write
    from adra.publish import AzureDevOpsWikiPublisher, LocalFilesystemPublisher, WikiPublisher

    assert is_write("publish")
    for cls in (LocalFilesystemPublisher, AzureDevOpsWikiPublisher):
        assert callable(cls.plan) and callable(cls.publish)
    assert isinstance(LocalFilesystemPublisher("x"), WikiPublisher)
