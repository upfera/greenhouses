"""An in-memory GitHub REST transport for offline provider tests.

It answers the endpoints the GitHub adapters use, keeps issues, pull requests,
comments, reviews, check runs, repository files and permissions in memory, and
records every request, write and timeout.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote

_NOT_FOUND: Final = 404
_INSTALLATION_VALUE: Final = "-".join(("fake", "installation", "value"))
_WRITE_PERMISSIONS: Final = frozenset({"admin", "write", "maintain", "push"})
_DEFAULT_APP_PERMISSIONS: Final = {
    "pull_requests": "write",
    "contents": "read",
    "issues": "read",
    "checks": "read",
    "metadata": "read",
    "administration": "read",
}
_REVIEW_STATES: Final = {
    "COMMENT": "COMMENTED",
    "APPROVE": "APPROVED",
    "REQUEST_CHANGES": "CHANGES_REQUESTED",
}


@dataclass(frozen=True)
class FakeHttpResponse:
    status: int
    body: bytes
    headers: Mapping[str, str]


def _json_response(status: int, document: object) -> FakeHttpResponse:
    return FakeHttpResponse(
        status, json.dumps(document).encode("utf-8"), {"content-type": "application/json"}
    )


def _header(headers: Mapping[str, str] | None, name: str) -> str:
    if headers is None:
        return ""
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return ""


class FakeGitHub:
    """A tiny in-memory GitHub API for one repository."""

    def __init__(
        self,
        *,
        repository: str = "owner/repo",
        slug: str = "triage-app",
        page_size: int = 100,
        token: str = _INSTALLATION_VALUE,
        app_permissions: Mapping[str, str] | None = None,
    ) -> None:
        self.repository = repository
        self.slug = slug
        self.page_size = page_size
        self.token = token
        self.app_permissions = dict(
            _DEFAULT_APP_PERMISSIONS if app_permissions is None else app_permissions
        )
        self.bot_login = f"{slug}[bot]"
        self.issues: dict[int, dict[str, object]] = {}
        self.comments: dict[int, list[dict[str, object]]] = {}
        self.pulls: dict[int, dict[str, object]] = {}
        self.pull_refs: dict[int, dict[str, str]] = {}
        self.reviews: dict[int, list[dict[str, object]]] = {}
        self.check_runs: dict[str, list[dict[str, object]]] = {}
        self.files: dict[tuple[str, str | None], str] = {}
        self.permissions: dict[str, str] = {}
        self.requests: list[tuple[str, str]] = []
        self.writes: list[tuple[str, str, bytes | None]] = []
        self.timeouts: list[float] = []
        self._next_comment_id = 100
        self._clock = 0

    def _stamp(self) -> str:
        self._clock += 1
        return f"2026-01-01T00:00:{self._clock:02d}Z"

    def _association(self, author: str) -> str:
        permission = self.permissions.get(author, "none")
        if permission == "admin":
            return "OWNER"
        if permission in _WRITE_PERMISSIONS:
            return "MEMBER"
        return "NONE"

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
            self.pulls.setdefault(
                number,
                {
                    "title": title,
                    "body": body,
                    "state": state,
                    "head": f"head-{number}",
                    "diff": "",
                },
            )
        self.issues[number] = entry
        self.comments[number] = []

    def add_pull_request(  # noqa: PLR0913 - mirrors the REST pull request fields
        self,
        number: int,
        *,
        title: str = "pull request",
        body: str = "",
        state: str = "open",
        head: str | None = None,
        diff: str = "",
        branch: str | None = None,
        base: str | None = None,
        merged: bool = False,
    ) -> None:
        self.add_issue(number, title=title, body=body, state=state, pull_request=True)
        pull = self.pulls[number]
        pull["title"] = title
        pull["body"] = body
        pull["state"] = state
        pull["head"] = f"head-{number}" if head is None else head
        pull["diff"] = diff
        if merged:
            pull["merged"] = True
        if branch is not None or base is not None:
            self.pull_refs[number] = {
                "head": branch or f"head-{number}",
                "base": base or "main",
            }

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
        pull = self.pulls.get(number)
        if pull is not None:
            if title is not None:
                pull["title"] = title
            if body is not None:
                pull["body"] = body
            if state is not None:
                pull["state"] = state

    def edit_pull_request(
        self,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
        head: str | None = None,
        diff: str | None = None,
    ) -> None:
        self.edit_issue(number, title=title, body=body, state=state)
        pull = self.pulls[number]
        if head is not None:
            pull["head"] = head
        if diff is not None:
            pull["diff"] = diff

    def close_issue(self, number: int) -> None:
        self.issues[number]["state"] = "closed"
        pull = self.pulls.get(number)
        if pull is not None:
            pull["state"] = "closed"

    def add_comment(
        self,
        number: int,
        *,
        author: str,
        body: str,
        permission: str | None = None,
        author_association: str | None = None,
    ) -> int:
        if permission is not None:
            self.permissions[author] = permission
        comment_id = self._next_comment_id
        self._next_comment_id += 1
        stamp = self._stamp()
        association = (
            self._association(author) if author_association is None else author_association
        )
        self.comments.setdefault(number, []).append(
            {
                "id": comment_id,
                "body": body,
                "user": {"login": author},
                "author_association": association,
                "created_at": stamp,
                "updated_at": stamp,
            }
        )
        return comment_id

    def edit_comment(
        self,
        number: int,
        comment_id: int,
        *,
        body: str | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> None:
        for comment in self.comments.get(number, []):
            if comment.get("id") == comment_id:
                updates = {"body": body, "created_at": created_at, "updated_at": updated_at}
                comment.update({key: value for key, value in updates.items() if value is not None})
                return

    def set_permission(self, login: str, permission: str) -> None:
        self.permissions[login] = permission
        association = self._association(login)
        for comments in self.comments.values():
            for comment in comments:
                user = comment.get("user")
                if isinstance(user, Mapping) and user.get("login") == login:
                    comment["author_association"] = association

    def add_collaborator(self, login: str, permission: str = "write") -> None:
        self.set_permission(login, permission)

    def add_review(
        self,
        number: int,
        *,
        author: str,
        body: str,
        event: str = "COMMENT",
    ) -> int:
        review_id = self._next_comment_id
        self._next_comment_id += 1
        self.reviews.setdefault(number, []).append(
            {
                "id": review_id,
                "body": body,
                "event": event,
                "state": _REVIEW_STATES.get(event, event),
                "user": {"login": author},
                "submitted_at": self._stamp(),
            }
        )
        return review_id

    def add_check_run(
        self,
        head: str,
        *,
        name: str = "ci",
        status: str = "completed",
        conclusion: str = "success",
    ) -> None:
        self.check_runs.setdefault(head, []).append(
            {"name": name, "status": status, "conclusion": conclusion}
        )

    def set_file(self, path: str, content: str, *, ref: str | None = None) -> None:
        self.files[(path, ref)] = content

    def issue_comments(self, number: int) -> list[dict[str, object]]:
        return self.comments.get(number, [])

    def pull_reviews(self, number: int) -> list[dict[str, object]]:
        return self.reviews.get(number, [])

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
        if method != "GET":
            self.writes.append((method, url, body))
        path, _, query = url.partition("?")
        params = {
            unquote(key): unquote(value)
            for key, value in (part.split("=", 1) for part in query.split("&") if "=" in part)
        }
        parts = [part for part in path.removeprefix("https://api.github.com").split("/") if part]
        document: object = None if body is None else json.loads(body.decode("utf-8"))
        return self._route(method, parts, params, document, headers)

    def _route(
        self,
        method: str,
        parts: list[str],
        params: Mapping[str, str],
        document: object,
        headers: Mapping[str, str] | None,
    ) -> FakeHttpResponse:
        if parts == ["app"]:
            return _json_response(200, {"slug": self.slug})
        if parts == ["app", "installations", "99", "access_tokens"]:
            return _json_response(201, {"token": self.token})
        owner, name = self.repository.split("/")
        base = ["repos", owner, name]
        if parts == [*base, "installation"]:
            return _json_response(200, {"id": 99})
        if parts[:3] == base:
            rest = parts[3:]
            for response in (
                self._route_issues(method, rest, params, document),
                self._route_pulls(method, rest, params, document, headers),
                self._route_repo(rest, params),
            ):
                if response is not None:
                    return response
        return _json_response(_NOT_FOUND, {"message": "not found"})

    def _route_issues(
        self,
        method: str,
        rest: list[str],
        params: Mapping[str, str],
        document: object,
    ) -> FakeHttpResponse | None:
        if rest[:1] != ["issues"]:
            return None
        if not self._app_allows("issues"):
            return _json_response(403, {"message": "Resource not accessible by integration"})
        if rest == ["issues"]:
            state = params.get("state")
            entries = [
                entry
                for entry in sorted(self.issues.values(), key=lambda item: int(str(item["number"])))
                if state is None or entry["state"] == state
            ]
            return self._page("/repos/" + self.repository + "/issues", list(entries), params)
        if len(rest) == 2 and rest[0] == "issues" and rest[1].isdigit():
            return self._issue(int(rest[1]))
        if len(rest) == 3 and rest[0] == "issues" and rest[1] == "comments":
            return self._comment_update(rest[2], document)
        if len(rest) == 3 and rest[0] == "issues" and rest[2] == "comments" and rest[1].isdigit():
            number = int(rest[1])
            if method == "POST":
                return self._create_comment(number, document)
            entries = list(self.comments.get(number, []))
            path = "/repos/" + self.repository + "/issues/" + rest[1] + "/comments"
            return self._page(path, list(entries), params)
        return None

    def _route_pulls(
        self,
        method: str,
        rest: list[str],
        params: Mapping[str, str],
        document: object,
        headers: Mapping[str, str] | None,
    ) -> FakeHttpResponse | None:
        if rest[:1] != ["pulls"]:
            return None
        if not self._app_allows("pull_requests"):
            return _json_response(403, {"message": "Resource not accessible by integration"})
        if rest == ["pulls"]:
            if method == "POST":
                return self._create_pull_request(document)
            state = params.get("state")
            head_filter = params.get("head")
            target = None if head_filter is None else head_filter.split(":", 1)[-1]
            entries = [
                self._pull_json(number, pull)
                for number, pull in sorted(self.pulls.items())
                if (state in (None, "all") or pull["state"] == state)
                and (target is None or self._pull_branch(number) == target)
            ]
            return self._page("/repos/" + self.repository + "/pulls", list(entries), params)
        if len(rest) == 2 and rest[0] == "pulls" and rest[1].isdigit():
            number = int(rest[1])
            if number not in self.pulls:
                return _json_response(_NOT_FOUND, {"message": "not found"})
            pull = self.pulls[number]
            if method == "PATCH":
                return self._update_pull_request(number, document)
            if "diff" in _header(headers, "accept"):
                return FakeHttpResponse(
                    200, str(pull["diff"]).encode("utf-8"), {"content-type": "text/plain"}
                )
            return _json_response(200, self._pull_json(number, pull))
        if len(rest) == 3 and rest[0] == "pulls" and rest[2] == "reviews" and rest[1].isdigit():
            number = int(rest[1])
            if method == "POST":
                return self._create_review(number, document)
            path = "/repos/" + self.repository + "/pulls/" + rest[1] + "/reviews"
            return self._page(path, list(self.reviews.get(number, [])), params)
        return None

    def _app_allows(self, permission: str) -> bool:
        return self.app_permissions.get(permission) in {"read", "write"}

    def _collaborator_json(self, login: str) -> dict[str, object]:
        permission = self.permissions.get(login, "none")
        rank = {
            "none": 0,
            "read": 1,
            "pull": 1,
            "triage": 2,
            "write": 3,
            "push": 3,
            "maintain": 4,
            "admin": 5,
        }.get(permission, 0)
        return {
            "login": login,
            "permissions": {
                "admin": rank >= 5,
                "maintain": rank >= 4,
                "push": rank >= 3,
                "triage": rank >= 2,
                "pull": rank >= 1,
            },
            "role_name": permission,
        }

    def _route_repo(self, rest: list[str], params: Mapping[str, str]) -> FakeHttpResponse | None:
        if len(rest) == 3 and rest[0] == "commits" and rest[2] == "check-runs":
            if not self._app_allows("checks"):
                return _json_response(403, {"message": "Resource not accessible by integration"})
            runs = list(self.check_runs.get(rest[1], []))
            requested = int(params.get("per_page", "100"))
            limit = min(requested, self.page_size)
            page = int(params.get("page", "1"))
            start = (page - 1) * limit
            headers: dict[str, str] = {"content-type": "application/json"}
            if start + limit < len(runs):
                next_params = dict(params)
                next_params["page"] = str(page + 1)
                query = "&".join(f"{key}={value}" for key, value in next_params.items())
                path = f"/repos/{self.repository}/commits/{rest[1]}/check-runs"
                headers["link"] = f'<https://api.github.com{path}?{query}>; rel="next"'
            document = {"total_count": len(runs), "check_runs": runs[start : start + limit]}
            return FakeHttpResponse(200, json.dumps(document).encode("utf-8"), headers)
        if len(rest) >= 2 and rest[0] == "contents":
            if not self._app_allows("contents"):
                return _json_response(403, {"message": "Resource not accessible by integration"})
            path = "/".join(rest[1:])
            ref = params.get("ref")
            content = self.files.get((path, ref), self.files.get((path, None)))
            if content is None:
                return _json_response(_NOT_FOUND, {"message": "not found"})
            return _json_response(
                200,
                {
                    "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                    "encoding": "base64",
                },
            )
        if rest == ["collaborators"]:
            if not self._app_allows("administration"):
                return _json_response(403, {"message": "Resource not accessible by integration"})
            entries = [self._collaborator_json(login) for login in sorted(self.permissions)]
            return self._page("/repos/" + self.repository + "/collaborators", list(entries), params)
        if len(rest) == 3 and rest[0] == "collaborators" and rest[2] == "permission":
            if not self._app_allows("administration"):
                return _json_response(403, {"message": "Resource not accessible by integration"})
            login = rest[1]
            return _json_response(
                200,
                {"permission": self.permissions.get(login, "none"), "user": {"login": login}},
            )
        return None

    def _pull_branch(self, number: int) -> str:
        refs = self.pull_refs.get(number)
        return f"head-{number}" if refs is None else refs["head"]

    def _pull_json(self, number: int, pull: Mapping[str, object]) -> dict[str, object]:
        head: dict[str, object] = {"sha": pull["head"]}
        base: dict[str, object] = {"sha": "base"}
        refs = self.pull_refs.get(number)
        if refs is not None:
            head["ref"] = refs["head"]
            base["ref"] = refs["base"]
        document = {key: pull[key] for key in ("title", "state", "body")}
        document.update(number=number, merged=bool(pull.get("merged")), head=head, base=base)
        return document

    def _create_pull_request(self, document: object) -> FakeHttpResponse:
        values = document if isinstance(document, Mapping) else {}
        fields = [values.get(key) for key in ("title", "body", "head", "base")]
        if not all(isinstance(value, str) and value for value in fields):
            return _json_response(422, {"message": "invalid pull request"})
        title, body, head, base = fields
        number = max([*self.issues, *self.pulls], default=0) + 1
        self.add_pull_request(
            number, title=str(title), body=str(body), branch=str(head), base=str(base)
        )
        return _json_response(201, self._pull_json(number, self.pulls[number]))

    def _update_pull_request(self, number: int, document: object) -> FakeHttpResponse:
        if not isinstance(document, Mapping):
            return _json_response(404, {"message": "not found"})
        title, body = document.get("title"), document.get("body")
        self.edit_pull_request(
            number,
            title=title if isinstance(title, str) else None,
            body=body if isinstance(body, str) else None,
        )
        return _json_response(200, self._pull_json(number, self.pulls[number]))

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

    def _create_review(self, number: int, document: object) -> FakeHttpResponse:
        if number not in self.pulls or not isinstance(document, Mapping):
            return _json_response(_NOT_FOUND, {"message": "not found"})
        event = str(document.get("event", "COMMENT"))
        body = str(document.get("body", ""))
        review_id = self.add_review(number, author=self.bot_login, body=body, event=event)
        review = self.reviews[number][-1]
        return _json_response(201, {"id": review_id, "body": review["body"]})
