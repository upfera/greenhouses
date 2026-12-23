"""GitHub as the first real provider, using only the HTTP owner for transport.

The adapter authenticates as a GitHub App: it signs a short-lived RS256 JWT with
the App private key, discovers the installation for the configured repository,
exchanges the JWT for an installation token, and uses that token for reads and
writes. Reads follow pagination, pull requests returned by the issues endpoint
are skipped, and comments are matched to the hidden triage marker only when the
author is the App's bot user.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Mapping
from typing import Final, Protocol
from urllib.parse import urlsplit

import jwt

from greenhouses.adapters import http
from greenhouses.core import (
    DeniedError,
    Publication,
    PublicationResult,
    SecretValue,
    WorkItem,
    WorkItemRef,
    checked_secret,
    revision_of,
)

API_ROOT: Final = "https://api.github.com"
_ACCEPT: Final = "application/vnd.github+json"
_API_VERSION: Final = "2022-11-28"
_MARKER: Final = re.compile(
    r"(?:^|\n)<!-- greenhouses:triage ref=(?P<ref>\S+) "
    r"revision=(?P<revision>\S+) fence=(?P<fence>\d+) -->\s*\Z"
)
_NEXT_LINK: Final = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class GitHubError(Exception):
    """The provider refused a request or returned an unexpected response."""


class HttpResponse(Protocol):
    """The response shape the adapter consumes from the HTTP owner."""

    @property
    def status(self) -> int: ...

    @property
    def body(self) -> bytes: ...

    @property
    def headers(self) -> Mapping[str, str]: ...


class HttpRequest(Protocol):
    """One HTTP request callable, with a mandatory timeout."""

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> HttpResponse: ...


def _marker_match(body: str) -> re.Match[str] | None:
    return _MARKER.search(body)


def _marker_text(reference: str, revision: str, fence: int) -> str:
    return f"<!-- greenhouses:triage ref={reference} revision={revision} fence={fence} -->"


def _parse_marker(body: str) -> tuple[str, str, int] | None:
    match = _marker_match(body)
    if match is None:
        return None
    return match.group("ref"), match.group("revision"), int(match.group("fence"))


def _deadline(timeout: float) -> float:
    return time.monotonic() + timeout


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if not 0 < remaining < math.inf:
        raise GitHubError("the GitHub request deadline is spent")
    return remaining


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


def _next_url(headers: Mapping[str, str]) -> str | None:
    link = _header(headers, "link")
    if link is None:
        return None
    match = _NEXT_LINK.search(link)
    return None if match is None else match.group(1)


def _page_url(url: str, expected_path: str) -> str:
    """Reject a pagination URL that leaves the GitHub API or the listing path."""
    parts = urlsplit(url)
    origin = urlsplit(API_ROOT)
    if (
        parts.scheme != origin.scheme
        or parts.netloc != origin.netloc
        or parts.path != expected_path
    ):
        raise GitHubError("GitHub returned a pagination link outside the repository API path")
    return url


def _app_jwt(app_id: str, private_key: str) -> str:
    now = int(time.time())
    payload = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    return jwt.encode(payload, private_key, algorithm="RS256")


def _comment_text(body: str) -> str:
    match = _marker_match(body)
    if match is None:
        return body
    return body[: match.start()].rstrip("\n")


def _comment_action(comment: Mapping[str, object]) -> str:
    created = comment.get("created_at")
    updated = comment.get("updated_at")
    if isinstance(created, str) and isinstance(updated, str) and created != updated:
        return "updated"
    return "created"


class GitHubProvider:
    """Reads open issues and publishes one managed triage comment per issue."""

    def __init__(
        self,
        *,
        repository: str,
        app_id: str,
        private_key: SecretValue,
        request: HttpRequest = http.request,
        timeout: float = http.DEFAULT_TIMEOUT,
        per_page: int = 100,
    ) -> None:
        parts = repository.split("/")
        if len(parts) != 2 or not all(parts):
            raise ValueError("the repository must be in owner/name form")
        if per_page <= 0:
            raise ValueError("per_page must be positive")
        self._repository = repository
        self._app_id = app_id
        self._private_key = private_key
        self._request = request
        self._timeout = timeout
        self._per_page = per_page
        self._token: SecretValue | None = None
        self._bot_login = ""
        self._actions: dict[tuple[str, str], str] = {}

    @property
    def bot_login(self) -> str:
        return self._bot_login

    def _remember_action(self, reference: WorkItemRef, revision: str, action: str) -> None:
        self._actions[(reference.id, revision)] = action

    def authenticate(self) -> SecretValue:
        """Exchange the App JWT for an installation token for the repository."""
        deadline = _deadline(self._timeout)
        app_jwt = _app_jwt(self._app_id, self._private_key.reveal())
        app = self._object(
            self._json(
                "GET",
                f"{API_ROOT}/app",
                timeout=_remaining(deadline),
                token=app_jwt,
            )
        )
        slug = self._field(app, "slug")
        installation = self._object(
            self._json(
                "GET",
                f"{API_ROOT}/repos/{self._repository}/installation",
                timeout=_remaining(deadline),
                token=app_jwt,
            )
        )
        installation_id = self._field(installation, "id")
        issued = self._object(
            self._json(
                "POST",
                f"{API_ROOT}/app/installations/{installation_id}/access_tokens",
                timeout=_remaining(deadline),
                token=app_jwt,
                body={},
            )
        )
        token_text = self._field(issued, "token")
        token = checked_secret(token_text)
        self._token = token
        self._bot_login = f"{slug}[bot]"
        return token

    def _object(self, value: object) -> Mapping[str, object]:
        if not isinstance(value, Mapping):
            raise GitHubError("GitHub returned a non-object response")
        return value

    def _field(self, document: Mapping[str, object], key: str) -> str:
        value = document.get(key)
        if value is None or isinstance(value, (dict, list)):
            raise GitHubError(f"GitHub response misses the field {key!r}")
        return str(value)

    def _token_text(self) -> str:
        if self._token is None:
            raise GitHubError("authenticate before using the provider")
        return self._token.reveal()

    def _send(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        token: str,
        body: Mapping[str, object] | None = None,
        accept: str = _ACCEPT,
    ) -> HttpResponse:
        response = self._request(
            method,
            url,
            timeout=timeout,
            headers={
                "Accept": accept,
                "Authorization": f"Bearer {token}",
                "User-Agent": "greenhouses",
                "X-GitHub-Api-Version": _API_VERSION,
            },
            body=None if body is None else json.dumps(body).encode("utf-8"),
        )
        if not 200 <= response.status < 300:
            raise GitHubError(f"GitHub returned status {response.status} for {method} {url}")
        return response

    def _decode(self, response: HttpResponse) -> object:
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise GitHubError("GitHub returned a response that is not JSON") from error

    def _json(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        token: str,
        body: Mapping[str, object] | None = None,
        accept: str = _ACCEPT,
    ) -> object:
        return self._decode(
            self._send(method, url, timeout=timeout, token=token, body=body, accept=accept)
        )

    def _pages(self, url: str, *, deadline: float, token: str) -> list[object]:
        expected_path = urlsplit(url).path
        entries: list[object] = []
        next_url: str | None = _page_url(url, expected_path)
        while next_url is not None:
            response = self._send("GET", next_url, timeout=_remaining(deadline), token=token)
            document = self._decode(response)
            if not isinstance(document, list):
                raise GitHubError("GitHub returned a non-list page")
            entries.extend(document)
            link = _next_url(response.headers)
            next_url = None if link is None else _page_url(link, expected_path)
        return entries

    def _to_work_item(self, entry: Mapping[str, object]) -> WorkItem:
        number = entry.get("number")
        title = entry.get("title")
        state = entry.get("state")
        if not isinstance(number, int) or not isinstance(title, str) or not isinstance(state, str):
            raise GitHubError("GitHub returned an issue without number, title or state")
        labels = entry.get("labels")
        names: list[str] = []
        if isinstance(labels, list):
            for label in labels:
                if isinstance(label, Mapping):
                    name = label.get("name")
                    if isinstance(name, str):
                        names.append(name)
        body = entry.get("body")
        content = {
            "title": title,
            "state": state,
            "labels": ",".join(sorted(names)),
            "body": "" if body is None else str(body),
        }
        return WorkItem(
            reference=WorkItemRef(str(number)),
            revision=revision_of(content),
            content=content,
        )

    def list_open_issues(self) -> tuple[WorkItem, ...]:
        """Return every open issue, skipping pull requests, across all pages."""
        token = self._token_text()
        url = (
            f"{API_ROOT}/repos/{self._repository}/issues"
            f"?state=open&per_page={self._per_page}&page=1"
        )
        items: list[WorkItem] = []
        deadline = _deadline(self._timeout)
        for entry in self._pages(url, deadline=deadline, token=token):
            if isinstance(entry, Mapping) and "pull_request" not in entry:
                items.append(self._to_work_item(entry))
        return tuple(items)

    def read(self, reference: WorkItemRef) -> WorkItem:
        token = self._token_text()
        document = self._json(
            "GET",
            f"{API_ROOT}/repos/{self._repository}/issues/{reference.id}",
            timeout=self._timeout,
            token=token,
        )
        return self._to_work_item(self._object(document))

    def _comments(self, reference: WorkItemRef, *, deadline: float) -> list[Mapping[str, object]]:
        token = self._token_text()
        url = (
            f"{API_ROOT}/repos/{self._repository}/issues/{reference.id}/comments"
            f"?per_page={self._per_page}&page=1"
        )
        comments: list[Mapping[str, object]] = []
        for entry in self._pages(url, deadline=deadline, token=token):
            if isinstance(entry, Mapping):
                comments.append(entry)
        return comments

    def _managed(
        self, reference: WorkItemRef, *, deadline: float
    ) -> tuple[Mapping[str, object], str, int] | None:
        for comment in self._comments(reference, deadline=deadline):
            user = comment.get("user")
            if not isinstance(user, Mapping) or user.get("login") != self._bot_login:
                continue
            body = comment.get("body")
            if not isinstance(body, str):
                continue
            parsed = _parse_marker(body)
            if parsed is None or parsed[0] != reference.id:
                continue
            return comment, parsed[1], parsed[2]
        return None

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        """Create or edit the one managed comment for the issue."""
        token = self._token_text()
        if publication.identity != self._bot_login:
            raise DeniedError("the publication identity is not the Triage App's bot user")
        comment_text = publication.artifact.content.get("comment")
        if comment_text is None:
            raise DeniedError("the artifact has no triage comment")
        reference = publication.item.reference
        revision = publication.item.revision
        marker = _marker_text(reference.id, revision, publication.fence)
        body = f"{comment_text}\n\n{marker}"
        deadline = _deadline(timeout)
        managed = self._managed(reference, deadline=deadline)
        if managed is not None:
            comment, previous_revision, previous_fence = managed
            if previous_revision == revision:
                existing_text = _comment_text(str(comment.get("body", "")))
                if existing_text != comment_text:
                    raise DeniedError("the publication key has a different comment payload")
                action = _comment_action(comment)
                self._remember_action(reference, revision, action)
                return PublicationResult(
                    key=publication.key,
                    revision=revision,
                    result=action,
                    fence=publication.fence,
                )
            if publication.fence <= 0 or publication.fence <= previous_fence:
                raise DeniedError("the publication fence is not above the previous fence")
            comment_id = self._field(comment, "id")
            self._json(
                "PATCH",
                f"{API_ROOT}/repos/{self._repository}/issues/comments/{comment_id}",
                timeout=_remaining(deadline),
                token=token,
                body={"body": body},
            )
            action = "updated"
        else:
            if publication.fence <= 0:
                raise DeniedError("the publication fence must be positive")
            self._json(
                "POST",
                f"{API_ROOT}/repos/{self._repository}/issues/{reference.id}/comments",
                timeout=_remaining(deadline),
                token=token,
                body={"body": body},
            )
            action = "created"
        self._remember_action(reference, revision, action)
        return PublicationResult(
            key=publication.key,
            revision=revision,
            result=action,
            fence=publication.fence,
        )

    def managed_state(self, reference: WorkItemRef) -> tuple[str, int] | None:
        """Return the App-authored managed comment's revision and fence, if any."""
        managed = self._managed(reference, deadline=_deadline(self._timeout))
        if managed is None:
            return None
        comment, revision, fence = managed
        self._remember_action(reference, revision, _comment_action(comment))
        return revision, fence

    def comment_action(self, item: WorkItem) -> str:
        """Describe the managed comment's last change for an outcome line."""
        cached = self._actions.get((item.reference.id, item.revision))
        if cached is not None:
            return cached
        managed = self._managed(item.reference, deadline=_deadline(self._timeout))
        if managed is None:
            return "updated"
        action = _comment_action(managed[0])
        self._remember_action(item.reference, item.revision, action)
        return action


from .review import ReviewProvider as _ReviewProvider  # noqa: E402 - exported after base

ReviewProvider = _ReviewProvider
GitHubReviewProvider = _ReviewProvider
PullRequestProvider = _ReviewProvider
GitHubPullRequestProvider = _ReviewProvider

from .git import CommandRunner as CommandRunner  # noqa: E402 - exported for composition
from .implement import ImplementProvider as _ImplementProvider  # noqa: E402 - exported after base

ImplementProvider = _ImplementProvider
GitHubImplementProvider = _ImplementProvider
