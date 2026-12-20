"""I-20: one transport helper for every provider call: retry with exponential backoff and
jitter on 429 and 5xx (honoring Retry-After, bounded attempts), never on another 4xx and
never for a non-idempotent write; paging that follows the provider's continuation until
exhausted, with a hard cap that is reported, never silent."""

from __future__ import annotations

import pytest

httpx = pytest.importorskip("httpx")


def _transport(responses: list, seen: list, sleeps: list, **policy):
    from adra.connectors.transport import HttpTransport, RetryPolicy

    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        return item(request) if callable(item) else item

    client = httpx.Client(base_url="https://api.example.org",
                          transport=httpx.MockTransport(handler))
    return HttpTransport(lambda: client, "example", policy=RetryPolicy(**policy),
                         sleep=sleeps.append, rng=lambda: 0.5)


def test_429_honors_retry_after_then_succeeds() -> None:
    seen, sleeps = [], []
    t = _transport([httpx.Response(429, headers={"Retry-After": "7"}),
                    httpx.Response(200, json={"ok": True})], seen, sleeps)
    assert t.request("GET", "/x").json() == {"ok": True}
    assert len(seen) == 2 and sleeps == [7.0]


def test_5xx_backs_off_exponentially_with_jitter_and_stops_after_max_attempts() -> None:
    from adra.connectors.base import ProviderHTTPError

    seen, sleeps = [], []
    t = _transport([httpx.Response(503)], seen, sleeps, max_attempts=4, base_delay_s=1.0,
                   max_delay_s=60.0, jitter=0.5)
    with pytest.raises(ProviderHTTPError) as info:
        t.request("GET", "/x")
    assert info.value.status_code == 503 and info.value.attempts == 4
    assert len(seen) == 4
    # base * 2**(n-1) * (1 + jitter * rng) with rng = 0.5
    assert sleeps == [1.25, 2.5, 5.0]


def test_backoff_is_capped_by_max_delay() -> None:
    seen, sleeps = [], []
    t = _transport([httpx.Response(500), httpx.Response(500), httpx.Response(200, json={})],
                   seen, sleeps, max_attempts=3, base_delay_s=10.0, max_delay_s=12.0, jitter=0.0)
    t.request("GET", "/x")
    assert sleeps == [10.0, 12.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_a_4xx_other_than_429_is_never_retried(status: int) -> None:
    from adra.connectors.base import ProviderHTTPError

    seen, sleeps = [], []
    t = _transport([httpx.Response(status, json={"message": "no"})], seen, sleeps)
    with pytest.raises(ProviderHTTPError) as info:
        t.request("GET", "/x")
    assert info.value.status_code == status and len(seen) == 1 and not sleeps


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_a_non_idempotent_write_is_never_retried(method: str) -> None:
    from adra.connectors.base import ProviderHTTPError

    seen, sleeps = [], []
    t = _transport([httpx.Response(503), httpx.Response(200, json={})], seen, sleeps)
    with pytest.raises(ProviderHTTPError):
        t.request(method, "/x", json={"a": 1})
    assert len(seen) == 1 and not sleeps


def test_an_idempotent_write_is_retried() -> None:
    seen, sleeps = [], []
    t = _transport([httpx.Response(502), httpx.Response(200, json={"vote": 10})], seen, sleeps)
    assert t.request("PUT", "/reviewers/1", json={"vote": 10}).json() == {"vote": 10}
    assert len(seen) == 2


def test_a_post_the_provider_makes_idempotent_may_be_retried() -> None:
    seen, sleeps = [], []
    t = _transport([httpx.Response(503), httpx.Response(200, json={})], seen, sleeps)
    t.request("POST", "/query", json={}, idempotent=True)
    assert len(seen) == 2


def test_a_network_error_is_retried_for_reads_only() -> None:
    from adra.connectors.base import ProviderHTTPError

    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    seen, sleeps = [], []
    t = _transport([boom, httpx.Response(200, json={})], seen, sleeps)
    t.request("GET", "/x")
    assert len(seen) == 2
    seen2, sleeps2 = [], []
    t2 = _transport([boom], seen2, sleeps2)
    with pytest.raises(ProviderHTTPError) as info:
        t2.request("POST", "/x", json={})
    assert info.value.status_code is None and len(seen2) == 1


# --- paging -----------------------------------------------------------------------------

def test_ado_paging_follows_the_continuation_token_until_exhausted() -> None:
    seen, sleeps = [], []
    pages = [
        httpx.Response(200, json={"value": [1, 2]}, headers={"x-ms-continuationtoken": "t2"}),
        httpx.Response(200, json={"value": [3, 4]}, headers={"x-ms-continuationtoken": "t3"}),
        httpx.Response(200, json={"value": [5]}),
    ]
    t = _transport(pages, seen, sleeps)
    items = t.paginate_ado("/list", top=2, cap=100)
    assert list(items) == [1, 2, 3, 4, 5] and not items.truncated and items.pages == 3
    assert [r.url.params.get("continuationToken") for r in seen] == [None, "t2", "t3"]


def test_ado_paging_by_skip_stops_on_a_short_page() -> None:
    seen, sleeps = [], []
    pages = [httpx.Response(200, json={"value": [1, 2]}),
             httpx.Response(200, json={"value": [3]})]
    t = _transport(pages, seen, sleeps)
    items = t.paginate_ado("/list", top=2, cap=100)
    assert list(items) == [1, 2, 3]
    assert [r.url.params.get("$skip") for r in seen] == ["0", "2"]


def test_ado_paging_by_next_skip_and_next_top() -> None:
    seen, sleeps = [], []
    pages = [httpx.Response(200, json={"changeEntries": [1], "nextSkip": 1, "nextTop": 1}),
             httpx.Response(200, json={"changeEntries": [2], "nextSkip": 0, "nextTop": 0})]
    t = _transport(pages, seen, sleeps)
    items = t.paginate_ado("/changes", items_key="changeEntries", top=1, cap=100)
    assert list(items) == [1, 2]


def test_paging_cap_is_reported_never_silent() -> None:
    seen, sleeps = [], []
    page = httpx.Response(200, json={"value": [1, 2]}, headers={"x-ms-continuationtoken": "more"})
    t = _transport([page], seen, sleeps)
    items = t.paginate_ado("/list", top=2, cap=5)
    assert len(items) == 5 and items.truncated and items.cap == 5
    assert "cap" in items.reason and "5" in items.reason


def test_github_paging_follows_link_rel_next() -> None:
    seen, sleeps = [], []
    nxt = '<https://api.example.org/items?page=2>; rel="next", <https://api.example.org/items?page=3>; rel="last"'
    pages = [httpx.Response(200, json=[1, 2], headers={"Link": nxt}),
             httpx.Response(200, json=[3], headers={"Link": '<https://api.example.org/items?page=3>; rel="next"'}),
             httpx.Response(200, json=[4])]
    t = _transport(pages, seen, sleeps)
    items = t.paginate_link("/items", cap=100)
    assert list(items) == [1, 2, 3, 4] and not items.truncated
    assert [r.url.params.get("page") for r in seen] == [None, "2", "3"]


def test_github_paging_cap_is_reported() -> None:
    seen, sleeps = [], []
    page = httpx.Response(200, json=[1, 2, 3], headers={"Link": '<https://api.example.org/i?page=2>; rel="next"'})
    t = _transport([page], seen, sleeps)
    items = t.paginate_link("/i", cap=4)
    assert len(items) == 4 and items.truncated


def test_adapters_share_the_transport_helper() -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo
    from adra.connectors.credentials import StaticCredentialSource
    from adra.connectors.github import GitHubRepo
    from adra.connectors.transport import HttpTransport

    ado = AzureDevOpsRepo("o", "p", "r", token="fake-pat")
    gh = GitHubRepo("o", "r", credentials=StaticCredentialSource("tok"))
    assert isinstance(ado.transport, HttpTransport) and isinstance(gh.transport, HttpTransport)


def test_ado_list_pull_requests_retries_a_429_and_pages() -> None:
    from adra.connectors.azure_devops import AzureDevOpsRepo

    calls: list = []
    sleeps: list = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        skip = int(request.url.params.get("$skip", "0"))
        top = int(request.url.params.get("$top", "100"))
        rows = [{"pullRequestId": n, "title": f"t{n}", "sourceRefName": "refs/heads/a",
                 "targetRefName": "refs/heads/main", "isDraft": n == 2,
                 "repository": {"webUrl": "https://dev.azure.com/o/p/_git/r"}}
                for n in range(skip + 1, min(skip + top, 3) + 1)]
        return httpx.Response(200, json={"value": rows})

    repo = AzureDevOpsRepo("o", "p", "r", token="fake-pat", sleep=sleeps.append, page_size=2)
    repo._client = httpx.Client(base_url="https://dev.azure.com", headers=repo._client.headers,
                                transport=httpx.MockTransport(handler))
    prs = repo.list_pull_requests()
    assert [p.number for p in prs] == [1, 2, 3] and sleeps == [2.0]
    assert [p.is_draft for p in prs] == [False, True, False]
    assert all(p.url.startswith("https://dev.azure.com/o/p/_git/r/pullrequest/") for p in prs)
