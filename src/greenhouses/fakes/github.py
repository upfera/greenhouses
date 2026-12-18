"""An in-memory GitHub REST transport for offline provider tests.

It answers the endpoints the GitHub adapter uses, keeps issues, comments,
pagination and timestamps in memory, and records every request timeout.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

_NOT_FOUND: Final = 404
_INSTALLATION_VALUE: Final = "-".join(("fake", "installation", "value"))


@dataclass(frozen=True)
class FakeHttpResponse:
    status: int
    body: bytes
    headers: Mapping[str, str]


def _json_response(status: int, document: object) -> FakeHttpResponse:
    return FakeHttpResponse(
        status, json.dumps(document).encode("utf-8"), {"content-type": "application/json"}
    )


class FakeGitHub:
    """A tiny in-memory GitHub API for one repository."""

    def __init__(
        self,
        *,
        repository: str = "owner/repo",
        slug: str = "triage-app",
        page_size: int = 100,
        token: str = _INSTALLATION_VALUE,
    ) -> None:
        self.repository = repository
        self.slug = slug
        self.page_size = page_size
        self.token = token
        self.bot_login = f"{slug}[bot]"
        self.issues: dict[int, dict[str, object]] = {}
        self.comments: dict[int, list[dict[str, object]]] = {}
        self.requests: list[tuple[str, str]] = []
        self.timeouts: list[float] = []
        self._next_comment_id = 100
        self._clock = 0

    def _stamp(self) -> str:
        self._clock += 1
        return f"2026-01-01T00:00:{self._clock:02d}Z"

    def add_issue(
        self,
        number: int,
        *,
        title: str = "issue",
        body: str = "",
        state: str = "open",
        labels: Iterable[str] = (),
        pull_request: bool = False,
    ) -> None:
        entry: dict[str, object] = {
            "number": number,
            "title": title,
            "state": state,
            "labels": [{"name": name} for name in labels],
            "body": body,
        }
        if pull_request:
            entry["pull_request"] = {}
        self.issues[number] = entry
        self.comments[number] = []

    def edit_issue(
        self,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
        labels: Iterable[str] | None = None,
    ) -> None:
        entry = self.issues[number]
        if title is not None:
            entry["title"] = title
        if body is not None:
            entry["body"] = body
        if state is not None:
            entry["state"] = state
        if labels is not None:
            entry["labels"] = [{"name": name} for name in labels]

    def close_issue(self, number: int) -> None:
        self.issues[number]["state"] = "closed"

    def add_comment(self, number: int, *, author: str, body: str) -> int:
        comment_id = self._next_comment_id
        self._next_comment_id += 1
        stamp = self._stamp()
        self.comments.setdefault(number, []).append(
            {
                "id": comment_id,
                "body": body,
                "user": {"login": author},
                "created_at": stamp,
                "updated_at": stamp,
            }
        )
        return comment_id

    def issue_comments(self, number: int) -> list[dict[str, object]]:
        return self.comments.get(number, [])

    def _page(
        self, path: str, entries: list[object], params: Mapping[str, str]
    ) -> FakeHttpResponse:
        requested = int(params.get("per_page", "100"))
        limit = min(requested, self.page_size)
        page = int(params.get("page", "1"))
        start = (page - 1) * limit
        chunk = entries[start : start + limit]
        headers: dict[str, str] = {"content-type": "application/json"}
        if start + limit < len(entries):
            next_params = dict(params)
            next_params["page"] = str(page + 1)
            query = "&".join(f"{key}={value}" for key, value in next_params.items())
            headers["link"] = f'<https://api.github.com{path}?{query}>; rel="next"'
        return FakeHttpResponse(200, json.dumps(chunk).encode("utf-8"), headers)

    def request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        self.timeouts.append(timeout)
        self.requests.append((method, url))
        path, _, query = url.partition("?")
        params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
        parts = [part for part in path.removeprefix("https://api.github.com").split("/") if part]
        document: object = None if body is None else json.loads(body.decode("utf-8"))
        return self._route(method, parts, params, document)

    def _route(
        self,
        method: str,
        parts: list[str],
        params: Mapping[str, str],
        document: object,
    ) -> FakeHttpResponse:
        if parts == ["app"]:
            return _json_response(200, {"slug": self.slug})
        if parts == ["app", "installations", "99", "access_tokens"]:
            return _json_response(201, {"token": self.token})
        owner, name = self.repository.split("/")
        base = ["repos", owner, name]
        if parts == [*base, "installation"]:
            return _json_response(200, {"id": 99})
        if parts == [*base, "issues"]:
            state = params.get("state")
            entries = [
                entry
                for entry in sorted(self.issues.values(), key=lambda item: int(str(item["number"])))
                if state is None or entry["state"] == state
            ]
            return self._page("/" + "/".join(parts), list(entries), params)
        if len(parts) == 5 and parts[:3] == base and parts[3] == "issues" and parts[4].isdigit():
            return self._issue(int(parts[4]))
        if (
            len(parts) == 6
            and parts[:3] == base
            and parts[3] == "issues"
            and parts[4] == "comments"
        ):
            return self._comment_update(parts[5], document)
        if (
            len(parts) == 6
            and parts[:3] == base
            and parts[3] == "issues"
            and parts[5] == "comments"
        ):
            number = int(parts[4])
            if method == "POST":
                return self._create_comment(number, document)
            entries = list(self.comments.get(number, []))
            return self._page("/" + "/".join(parts), list(entries), params)
        return _json_response(_NOT_FOUND, {"message": "not found"})

    def _issue(self, number: int) -> FakeHttpResponse:
        entry = self.issues.get(number)
        if entry is None:
            return _json_response(_NOT_FOUND, {"message": "not found"})
        return _json_response(200, entry)

    def _create_comment(self, number: int, document: object) -> FakeHttpResponse:
        if number not in self.issues or not isinstance(document, Mapping):
            return _json_response(_NOT_FOUND, {"message": "not found"})
        text = document.get("body")
        comment_id = self.add_comment(number, author=self.bot_login, body=str(text))
        comment = self.comments[number][-1]
        return _json_response(201, {"id": comment_id, "body": comment["body"]})

    def _comment_update(self, comment_id: str, document: object) -> FakeHttpResponse:
        if not isinstance(document, Mapping):
            return _json_response(_NOT_FOUND, {"message": "not found"})
        text = document.get("body")
        for comments in self.comments.values():
            for comment in comments:
                if str(comment["id"]) == comment_id:
                    comment["body"] = str(text)
                    comment["updated_at"] = self._stamp()
                    return _json_response(200, comment)
        return _json_response(_NOT_FOUND, {"message": "not found"})
