"""The GitHub adapter: authentication, pagination, managed comments and errors."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping

import jwt
import pytest
from triage_support import private_key_text, public_key_text

from greenhouses.adapters.github import (
    GitHubError,
    GitHubProvider,
    _comment_text,
    _next_url,
    _parse_marker,
)
from greenhouses.core import (
    DeniedError,
    Publication,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    checked_secret,
    revision_of,
)
from greenhouses.fakes import FakeHttpResponse

_TEST_VALUE: str = "-".join(("test", "installation", "value"))
_FAKE_TOKEN: str = "-".join(("token", "value", "for", "tests"))


class FakeMonotonic:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _document(
    value: object, status: int = 200, headers: dict[str, str] | None = None
) -> FakeHttpResponse:
    return FakeHttpResponse(status, json.dumps(value).encode("utf-8"), headers or {})


class ScriptedHttp:
    def __init__(
        self,
        responses: list[FakeHttpResponse],
        *,
        on_request: Callable[[], None] | None = None,
    ) -> None:
        self._responses = list(responses)
        self._on_request = on_request
        self.calls: list[tuple[str, str, float, Mapping[str, str] | None, bytes | None]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        self.calls.append((method, url, timeout, headers, body))
        if self._on_request is not None:
            self._on_request()
        if not self._responses:
            raise AssertionError(f"unexpected request {method} {url}")
        return self._responses.pop(0)


def _provider(
    responses: list[FakeHttpResponse] | None = None,
    *,
    bot: str = "triage-app[bot]",
    token: str | None = _FAKE_TOKEN,
    on_request: Callable[[], None] | None = None,
) -> tuple[GitHubProvider, ScriptedHttp]:
    http = ScriptedHttp(responses or [], on_request=on_request)
    provider = GitHubProvider(
        repository="owner/repo",
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=http.request,
    )
    if token is not None:
        provider._token = checked_secret(token)
        provider._bot_login = bot
    return provider, http


def _item(number: str = "1", body: str = "body") -> WorkItem:
    content = {"title": "T", "state": "open", "labels": "", "body": body}
    return WorkItem(WorkItemRef(number), revision_of(content), content)


def _artifact(item: WorkItem, comment: str | None = "Comment text") -> ResultArtifact:
    content = {"ref": item.reference.id, "revision": item.revision}
    if comment is not None:
        content["comment"] = comment
    return ResultArtifact(version="1", summary="triage", content=content)


def _comment(
    body: str,
    *,
    login: str = "triage-app[bot]",
    comment_id: str = "55",
    created: str = "t0",
    updated: str | None = None,
) -> dict[str, object]:
    return {
        "id": comment_id,
        "body": body,
        "user": {"login": login},
        "created_at": created,
        "updated_at": created if updated is None else updated,
    }


def test_constructor_validates_repository_and_page_size() -> None:
    for repository in ("owner", "owner/repo/extra", "/repo", "owner/", ""):
        with pytest.raises(ValueError, match="owner/name"):
            GitHubProvider(
                repository=repository,
                app_id="1",
                private_key=checked_secret(_TEST_VALUE),
                request=ScriptedHttp([]).request,
            )
    with pytest.raises(ValueError, match="per_page"):
        GitHubProvider(
            repository="owner/repo",
            app_id="1",
            private_key=checked_secret(_TEST_VALUE),
            request=ScriptedHttp([]).request,
            per_page=0,
        )


def test_authenticate_signs_a_jwt_and_exchanges_it_for_an_installation_token() -> None:
    http = ScriptedHttp(
        [
            _document({"slug": "triage-app"}),
            _document({"id": 77}),
            _document({"token": _TEST_VALUE}, status=201),
        ]
    )
    provider = GitHubProvider(
        repository="owner/repo",
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=http.request,
        timeout=7.5,
    )
    token = provider.authenticate()
    assert token.reveal() == _TEST_VALUE
    assert provider.bot_login == "triage-app[bot]"
    assert [call[0] for call in http.calls] == ["GET", "GET", "POST"]
    assert [call[1].split("?")[0] for call in http.calls] == [
        "https://api.github.com/app",
        "https://api.github.com/repos/owner/repo/installation",
        "https://api.github.com/app/installations/77/access_tokens",
    ]
    assert all(0 < call[2] <= 7.5 for call in http.calls)
    assert [call[2] for call in http.calls] == sorted(
        (call[2] for call in http.calls), reverse=True
    )
    headers = http.calls[0][3]
    assert headers is not None
    jwt_text = headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(jwt_text, public_key_text(), algorithms=["RS256"])
    assert claims["iss"] == "42"
    assert http.calls[2][4] == b"{}"


def test_authenticate_shares_one_deadline_across_all_its_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonic()
    monkeypatch.setattr(time, "monotonic", clock)
    http = ScriptedHttp(
        [
            _document({"slug": "triage-app"}),
            _document({"id": 77}),
            _document({"token": _TEST_VALUE}, status=201),
        ],
        on_request=lambda: clock.advance(1.0),
    )
    provider = GitHubProvider(
        repository="owner/repo",
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=http.request,
        timeout=7.5,
    )
    provider.authenticate()
    assert [call[2] for call in http.calls] == [7.5, 6.5, 5.5]


def test_authentication_errors_reject_missing_fields_and_non_objects() -> None:
    cases = [
        _document({}),
        _document({"slug": {"nested": True}}),
    ]
    for response in cases:
        provider, _ = _provider([response], token=None)
        with pytest.raises(GitHubError, match="field"):
            provider.authenticate()
    provider, _ = _provider([_document([])], token=None)
    with pytest.raises(GitHubError, match="non-object"):
        provider.authenticate()


def test_methods_require_authentication() -> None:
    provider, _ = _provider(token=None)
    with pytest.raises(GitHubError, match="authenticate"):
        provider.list_open_issues()
    with pytest.raises(GitHubError, match="authenticate"):
        provider.read(WorkItemRef("1"))


def test_read_and_pages_reject_non_success_bad_json_and_non_objects() -> None:
    provider, _ = _provider([FakeHttpResponse(500, b"{}", {})])
    with pytest.raises(GitHubError, match="status 500"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider([FakeHttpResponse(200, b"not json", {})])
    with pytest.raises(GitHubError, match="not JSON"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider([_document([])])
    with pytest.raises(GitHubError, match="non-object"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider([_document({"not": "a list"})])
    with pytest.raises(GitHubError, match="non-list"):
        provider.list_open_issues()


def test_list_open_issues_follows_links_skips_pull_requests_and_normalises_content() -> None:
    first = _document(
        [
            "not a mapping",
            {
                "number": 1,
                "title": "One",
                "state": "open",
                "labels": [{"name": "z"}, {"name": "a"}, "plain", {"name": 3}],
                "body": None,
            },
            {"number": 9, "title": "PR", "state": "open", "pull_request": {}},
        ],
        headers={"Link": '<https://api.github.com/repos/owner/repo/issues?page=2>; rel="next"'},
    )
    second = _document(
        [
            {
                "number": 2,
                "title": "Two",
                "state": "open",
                "labels": "none",
                "body": "text",
            }
        ]
    )
    provider, http = _provider([first, second])
    items = provider.list_open_issues()
    assert [item.reference.id for item in items] == ["1", "2"]
    assert items[0].content == {
        "title": "One",
        "state": "open",
        "labels": "a,z",
        "body": "",
    }
    assert items[0].revision == revision_of(items[0].content)
    assert items[1].content["labels"] == ""
    assert len(http.calls) == 2


@pytest.mark.parametrize(
    "link",
    [
        '<https://evil.example/repos/owner/repo/issues?page=2>; rel="next"',
        '<http://api.github.com/repos/owner/repo/issues?page=2>; rel="next"',
        '<https://user@api.github.com/repos/owner/repo/issues?page=2>; rel="next"',
        '<https://api.github.com:8443/repos/owner/repo/issues?page=2>; rel="next"',
        '<https://api.github.com/repos/other/repo/issues?page=2>; rel="next"',
        '<https://api.github.com/repos/owner/repo/issues/1/comments?page=2>; rel="next"',
        '<https://api.github.com/app?page=2>; rel="next"',
        '</repos/owner/repo/issues?page=2>; rel="next"',
    ],
)
def test_list_open_issues_rejects_pagination_links_outside_the_repository_api(link: str) -> None:
    first = _document(
        [{"number": 1, "title": "One", "state": "open", "labels": [], "body": ""}],
        headers={"Link": link},
    )
    provider, http = _provider([first])
    with pytest.raises(GitHubError, match="pagination"):
        provider.list_open_issues()
    assert len(http.calls) == 1
    assert http.calls[0][1].startswith("https://api.github.com/repos/owner/repo/issues?")


def test_pagination_rejects_a_later_unsafe_link_and_comment_listing_does_too() -> None:
    first = _document(
        [{"number": 1, "title": "One", "state": "open", "labels": [], "body": ""}],
        headers={"Link": '<https://api.github.com/repos/owner/repo/issues?page=2>; rel="next"'},
    )
    second = _document(
        [],
        headers={"Link": '<https://evil.example/steal?page=3>; rel="next"'},
    )
    provider, http = _provider([first, second])
    with pytest.raises(GitHubError, match="pagination"):
        provider.list_open_issues()
    assert [call[1] for call in http.calls] == [
        "https://api.github.com/repos/owner/repo/issues?state=open&per_page=100&page=1",
        "https://api.github.com/repos/owner/repo/issues?page=2",
    ]
    comments = _document(
        [_comment("no marker")],
        headers={"Link": '<https://evil.example/steal?page=2>; rel="next"'},
    )
    provider, http = _provider([comments])
    with pytest.raises(GitHubError, match="pagination"):
        provider.comment_action(_item())
    assert len(http.calls) == 1
    assert http.calls[0][1].startswith("https://api.github.com/repos/owner/repo/issues/1/comments?")


@pytest.mark.parametrize(
    "entry",
    [
        {"title": "T", "state": "open"},
        {"number": 1, "title": 4, "state": "open"},
        {"number": 1, "title": "T", "state": None},
    ],
)
def test_to_work_item_rejects_missing_or_wrong_fields(entry: dict[str, object]) -> None:
    provider, _ = _provider()
    with pytest.raises(GitHubError, match="number, title or state"):
        provider._to_work_item(entry)


def test_header_helpers_parse_links_and_trailing_markers() -> None:
    marker = "<!-- greenhouses:triage ref=3 revision=abc fence=7 -->"
    assert _next_url({}) is None
    assert _next_url({"Link": '<https://x>; rel="last"'}) is None
    assert _next_url({"LINK": '<https://x>; rel="next"'}) == "https://x"
    assert _parse_marker("no marker") is None
    assert _comment_text("plain text") == "plain text"
    assert _parse_marker(marker) == ("3", "abc", 7)
    assert _parse_marker(f"Comment\n\n{marker}") == ("3", "abc", 7)
    assert _parse_marker(f"Comment\n\n{marker}\n") == ("3", "abc", 7)
    assert _parse_marker(f"{marker}\nmore") is None
    assert _parse_marker(f"before {marker}") is None
    assert _comment_text(f"Comment\n\n{marker}") == "Comment"
    assert _comment_text(f"Mentions {marker} inline\n\n{marker}") == f"Mentions {marker} inline"


def test_managed_comment_matching_ignores_other_authors_and_bad_bodies() -> None:
    item = _item("1")
    responses = [
        _document(
            [
                "not a mapping",
                {"body": "x", "user": "not a mapping"},
                _comment("no marker", login="someone"),
                {"id": 1, "body": 5, "user": {"login": "triage-app[bot]"}},
                _comment("no marker here"),
                _comment("<!-- greenhouses:triage ref=9 revision=r fence=1 -->"),
            ]
        )
    ]
    provider, _ = _provider(responses)
    assert provider.comment_action(item) == "updated"


def test_comment_action_reads_creation_and_edit_timestamps() -> None:
    item = _item("1")
    marker = "<!-- greenhouses:triage ref=1 revision=r fence=1 -->"
    provider, _ = _provider([_document([_comment(marker)])])
    assert provider.comment_action(item) == "created"
    provider, _ = _provider([_document([_comment(marker, updated="t1")])])
    assert provider.comment_action(item) == "updated"


def test_managed_state_returns_the_app_comment_revision_and_fence() -> None:
    item = _item("1")
    marker = f"<!-- greenhouses:triage ref=1 revision={item.revision} fence=9 -->"
    provider, _ = _provider([_document([_comment(marker, login="someone")])])
    assert provider.managed_state(item.reference) is None
    provider, _ = _provider([_document([_comment(marker)])])
    assert provider.managed_state(item.reference) == (item.revision, 9)


def test_publish_refuses_wrong_identity_and_missing_comment() -> None:
    item = _item()
    provider, _ = _provider()
    wrong = Publication.for_item("triage", item, "someone-else", _artifact(item), 1)
    with pytest.raises(DeniedError, match="identity"):
        provider.publish(wrong, timeout=1.0)
    missing = Publication.for_item(
        "triage", item, provider.bot_login, _artifact(item, comment=None), 1
    )
    with pytest.raises(DeniedError, match="no triage comment"):
        provider.publish(missing, timeout=1.0)


def test_publish_creates_a_comment_and_returns_created() -> None:
    item = _item()
    provider, http = _provider([_document([]), _document({"id": 5}, status=201)])
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 1)
    result = provider.publish(publication, timeout=2.0)
    assert result.result == "created"
    assert [call[0] for call in http.calls] == ["GET", "POST"]
    post_body = http.calls[1][4]
    assert post_body is not None
    sent = json.loads(post_body)
    assert "Comment text" in sent["body"]
    assert f"ref={item.reference.id}" in sent["body"]
    assert f"revision={item.revision}" in sent["body"]


def test_publish_rejects_zero_fence_for_a_new_comment() -> None:
    item = _item()
    provider, _ = _provider([_document([])])
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 0)
    with pytest.raises(DeniedError, match="positive"):
        provider.publish(publication, timeout=1.0)


def test_publish_deduplicates_a_same_revision_comment_before_fence_checks() -> None:
    item = _item()
    marker = f"<!-- greenhouses:triage ref=1 revision={item.revision} fence=9 -->"
    body = f"Comment text\n\n{marker}"
    provider, http = _provider([_document([_comment(body)])])
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 1)
    result = provider.publish(publication, timeout=1.0)
    assert result.result == "created"
    assert [call[0] for call in http.calls] == ["GET"]
    provider, _ = _provider([_document([_comment(body)])])
    changed = Publication.for_item(
        "triage", item, provider.bot_login, _artifact(item, comment="Different"), 1
    )
    with pytest.raises(DeniedError, match="different comment payload"):
        provider.publish(changed, timeout=1.0)


def test_publish_updates_in_place_and_checks_the_fence() -> None:
    item = _item()
    old_marker = "<!-- greenhouses:triage ref=1 revision=old fence=2 -->"
    provider, http = _provider([_document([_comment(old_marker)]), _document({"id": 55})])
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 3)
    result = provider.publish(publication, timeout=1.0)
    assert result.result == "updated"
    assert [call[0] for call in http.calls] == ["GET", "PATCH"]
    assert http.calls[1][1].endswith("/issues/comments/55")
    provider, _ = _provider([_document([_comment(old_marker)])])
    stale = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 2)
    with pytest.raises(DeniedError, match="fence"):
        provider.publish(stale, timeout=1.0)


def test_publish_ignores_marker_shaped_text_inside_the_comment_body() -> None:
    old_item = _item(body="old")
    item = _item(body="new")
    embedded = f"<!-- greenhouses:triage ref=1 revision={old_item.revision} fence=99 -->"
    comment_text = f"Body mentions {embedded} inline"
    old_marker = f"<!-- greenhouses:triage ref=1 revision={old_item.revision} fence=2 -->"
    body = f"{comment_text}\n\n{old_marker}"
    provider, http = _provider([_document([_comment(body)]), _document({"id": 55})])
    publication = Publication.for_item(
        "triage", item, provider.bot_login, _artifact(item, comment="New comment"), 3
    )
    result = provider.publish(publication, timeout=1.0)
    assert result.result == "updated"
    assert [call[0] for call in http.calls] == ["GET", "PATCH"]

    same_revision = Publication.for_item(
        "triage", old_item, provider.bot_login, _artifact(old_item, comment=comment_text), 1
    )
    provider, http = _provider([_document([_comment(body)])])
    assert provider.publish(same_revision, timeout=1.0).result == "created"
    assert [call[0] for call in http.calls] == ["GET"]


def test_publish_shares_one_deadline_across_listing_pages_and_the_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonic()
    monkeypatch.setattr(time, "monotonic", clock)
    first_page = _document(
        [],
        headers={
            "Link": '<https://api.github.com/repos/owner/repo/issues/1/comments?page=2>; rel="next"'
        },
    )
    second_page = _document([])
    created = _document({"id": 5}, status=201)
    provider, http = _provider(
        [first_page, second_page, created],
        on_request=lambda: clock.advance(0.5),
    )
    item = _item()
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 1)
    provider.publish(publication, timeout=2.0)
    assert http.calls[0][2] == 2.0
    assert http.calls[1][2] == 1.5
    assert http.calls[2][2] == 1.0


def test_publish_stops_when_the_publication_deadline_is_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonic()
    monkeypatch.setattr(time, "monotonic", clock)
    provider, http = _provider([_document([])], on_request=lambda: clock.advance(2.0))
    item = _item()
    publication = Publication.for_item("triage", item, provider.bot_login, _artifact(item), 1)
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider.publish(publication, timeout=2.0)
    assert [call[0] for call in http.calls] == ["GET"]


def test_list_open_issues_shares_one_deadline_across_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonic()
    monkeypatch.setattr(time, "monotonic", clock)
    first = _document(
        [{"number": 1, "title": "One", "state": "open", "labels": [], "body": ""}],
        headers={"Link": '<https://api.github.com/repos/owner/repo/issues?page=2>; rel="next"'},
    )
    second = _document([{"number": 2, "title": "Two", "state": "open", "labels": [], "body": ""}])
    provider, http = _provider([first, second], on_request=lambda: clock.advance(0.75))
    items = provider.list_open_issues()
    assert [item.reference.id for item in items] == ["1", "2"]
    assert http.calls[0][2] == 30.0
    assert http.calls[1][2] == 29.25
