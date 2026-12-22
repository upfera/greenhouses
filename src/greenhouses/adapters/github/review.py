"""GitHub pull-request review: runtime reads, review publication and round limits.

The provider reads every review input at run time — head revision, diff, check
results, the closing issue, and ``AGENTS.md`` at the head — builds the work item
from them, and publishes one ``COMMENT`` review or a single maintainer note under
the Reviewer App's bot user. It never approves, requests changes or edits the
pull request.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote, urlsplit

from greenhouses.adapters import http
from greenhouses.core import (
    DeniedError,
    Publication,
    PublicationResult,
    SecretValue,
    StaleError,
    WorkItem,
    WorkItemRef,
    revision_of,
)

from . import (
    _ACCEPT,
    _API_VERSION,
    API_ROOT,
    GitHubError,
    GitHubProvider,
    HttpRequest,
    _deadline,
    _next_url,
    _page_url,
)

_DIFF_ACCEPT: Final = "application/vnd.github.v3.diff"
_CLOSES: Final = re.compile(r"\bcloses?\s+#(\d+)\b", re.IGNORECASE)
_CRITERION_ITEM: Final = re.compile(r"^(?:[-*]\s*(?:\[[ xX]\]\s*)?|\d+[.)]\s+)(?P<text>.+)$")
_REVIEW_MARKER: Final = re.compile(
    r"(?:^|\n)<!-- greenhouses:review ref=(?P<ref>\S+) "
    r"revision=(?P<revision>\S+) round=(?P<round>\d+)"
    r"(?: blocking=(?P<blocking>[01]))? -->\s*\Z"
)
_NOTE_MARKER: Final = re.compile(
    r"(?:^|\n)<!-- greenhouses:review-note ref=(?P<ref>\S+) "
    r"revision=(?P<revision>\S+) -->\s*\Z"
)
_NOTE_TEXT: Final = (
    "Greenhouses has reviewed this pull request for two rounds with blocking "
    "findings. The maintainer decides how to proceed; comment `/review` to allow "
    "one more review round."
)
_WRITE_PERMISSIONS: Final = frozenset({"admin", "maintain", "write", "push"})


@dataclass(frozen=True)
class _Review:
    round: int
    head: str
    blocking: bool
    submitted_at: str


@dataclass(frozen=True)
class _Finding:
    severity: str
    text: str
    category: str | None
    criterion_index: int | None


def _section_lines(body: str, title: str) -> tuple[str, ...]:
    lines: list[str] = []
    inside = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip().rstrip(":").lower()
            if title in heading:
                inside = True
                continue
            if inside:
                break
        if inside:
            lines.append(line)
    return tuple(lines)


def _criteria(body: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in _section_lines(body, "acceptance criteria"):
        match = _CRITERION_ITEM.match(line.strip())
        if match is not None:
            items.append(match.group("text").strip())
    return tuple(items)


def _out_of_scope(body: str) -> str:
    lines = [line.strip() for line in _section_lines(body, "out of scope") if line.strip()]
    return "\n".join(lines)


def _closing_issue(body: str) -> int | None:
    match = _CLOSES.search(body)
    return None if match is None else int(match.group(1))


def _has_blocking(body: str) -> bool:
    """Fallback for reviews published before the marker carried the flag."""
    lines = _section_lines(body, "blocking findings")
    return any(line.strip().startswith("- **blocking**") for line in lines)


def _timestamp(entry: Mapping[str, object]) -> str:
    value = entry.get("submitted_at") or entry.get("created_at")
    return value if isinstance(value, str) else ""


def _has_write(document: Mapping[str, object]) -> bool:
    """Read effective repository permission; author association proves nothing."""
    permission = document.get("permission")
    if isinstance(permission, str) and permission.lower() in _WRITE_PERMISSIONS:
        return True
    role = document.get("role_name")
    if isinstance(role, str) and role.lower() in _WRITE_PERMISSIONS:
        return True
    permissions = document.get("permissions")
    if isinstance(permissions, Mapping):
        return any(permissions.get(key) is True for key in ("admin", "maintain", "push"))
    return False


def _findings(content: Mapping[str, str]) -> tuple[_Finding, ...]:
    raw = content.get("findings")
    if not isinstance(raw, str):
        raise DeniedError("the review artifact has no findings")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        raise DeniedError("the review artifact findings are not JSON") from error
    if not isinstance(document, list):
        raise DeniedError("the review artifact findings are not a list")
    findings: list[_Finding] = []
    for entry in document:
        if not isinstance(entry, Mapping):
            raise DeniedError("a review finding is not an object")
        severity = entry.get("severity")
        text = entry.get("text")
        if (
            not isinstance(severity, str)
            or severity not in {"blocking", "non-blocking"}
            or not isinstance(text, str)
        ):
            raise DeniedError("a review finding has an invalid severity or text")
        category = entry.get("category")
        criterion = entry.get("criterion_index", entry.get("criterion", entry.get("index")))
        findings.append(
            _Finding(
                severity=str(severity),
                text=text,
                category=category if isinstance(category, str) else None,
                criterion_index=(
                    criterion
                    if isinstance(criterion, int) and not isinstance(criterion, bool)
                    else None
                ),
            )
        )
    return tuple(findings)


def _format_blocking(finding: _Finding) -> str:
    tag = finding.category or "uncategorized"
    if finding.category == "acceptance-criterion" and finding.criterion_index is not None:
        tag = f"{tag} {finding.criterion_index}"
    return f"- **blocking** [{tag}]: {finding.text}"


def _format_review(
    findings: tuple[_Finding, ...], reference: str, head: str, round_number: int
) -> str:
    blocking = [finding for finding in findings if finding.severity == "blocking"]
    follow_ups = [finding for finding in findings if finding.severity != "blocking"]
    lines = ["## Blocking findings"]
    if blocking:
        lines.extend(_format_blocking(finding) for finding in blocking)
    else:
        lines.append("None.")
    lines.extend(["", "## Follow-ups"])
    if follow_ups:
        lines.extend(f"- **non-blocking**: {finding.text}" for finding in follow_ups)
    else:
        lines.append("None.")
    blocking_flag = "1" if blocking else "0"
    lines.extend(
        [
            "",
            f"<!-- greenhouses:review ref={reference} revision={head} "
            f"round={round_number} blocking={blocking_flag} -->",
        ]
    )
    return "\n".join(lines)


def _format_note(reference: str, head: str) -> str:
    return f"{_NOTE_TEXT}\n\n<!-- greenhouses:review-note ref={reference} revision={head} -->"


class ReviewProvider(GitHubProvider):
    """Reads open pull requests and publishes one Reviewer App review per head."""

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
        super().__init__(
            repository=repository,
            app_id=app_id,
            private_key=private_key,
            request=request,
            timeout=timeout,
            per_page=per_page,
        )
        self._review_actions: dict[tuple[str, str], str] = {}

    def _headers(self, token: str, accept: str = _ACCEPT) -> dict[str, str]:
        return {
            "Accept": accept,
            "Authorization": f"Bearer {token}",
            "User-Agent": "greenhouses",
            "X-GitHub-Api-Version": _API_VERSION,
        }

    def _pull_document(
        self, reference: WorkItemRef, *, deadline: float, token: str
    ) -> Mapping[str, object]:
        document = self._json(
            "GET",
            f"{API_ROOT}/repos/{self._repository}/pulls/{reference.id}",
            timeout=self._remaining(deadline),
            token=token,
        )
        return self._object(document)

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if not 0 < remaining < float("inf"):
            raise GitHubError("the GitHub request deadline is spent")
        return remaining

    def _head_of(self, document: Mapping[str, object]) -> str:
        head = document.get("head")
        if not isinstance(head, Mapping) or not isinstance(head.get("sha"), str):
            raise GitHubError("GitHub returned a pull request without a head revision")
        return str(head["sha"])

    def _diff(self, reference: WorkItemRef, *, deadline: float, token: str) -> str:
        response = self._send(
            "GET",
            f"{API_ROOT}/repos/{self._repository}/pulls/{reference.id}",
            timeout=self._remaining(deadline),
            token=token,
            accept=_DIFF_ACCEPT,
        )
        return response.body.decode("utf-8", errors="replace")

    def _checks(self, head: str, *, deadline: float, token: str) -> str:
        url = (
            f"{API_ROOT}/repos/{self._repository}/commits/{head}/check-runs"
            f"?per_page={self._per_page}&page=1"
        )
        expected_path = urlsplit(url).path
        next_url: str | None = _page_url(url, expected_path)
        normalized: list[dict[str, str]] = []
        while next_url is not None:
            response = self._send("GET", next_url, timeout=self._remaining(deadline), token=token)
            root = self._object(self._decode(response))
            runs = root.get("check_runs")
            if not isinstance(runs, list):
                raise GitHubError("GitHub returned check runs without a list")
            normalized.extend(
                {key: str(run.get(key, "")) for key in ("name", "status", "conclusion")}
                for run in runs
                if isinstance(run, Mapping)
            )
            link = _next_url(response.headers)
            next_url = None if link is None else _page_url(link, expected_path)
        return json.dumps(normalized, sort_keys=True, separators=(",", ":"))

    def _issue_document(self, number: int, *, deadline: float, token: str) -> Mapping[str, object]:
        document = self._json(
            "GET",
            f"{API_ROOT}/repos/{self._repository}/issues/{number}",
            timeout=self._remaining(deadline),
            token=token,
        )
        return self._object(document)

    def _agents_md(self, head: str, *, deadline: float, token: str) -> str:
        response = self._request(
            "GET",
            f"{API_ROOT}/repos/{self._repository}/contents/AGENTS.md?ref={head}",
            timeout=self._remaining(deadline),
            headers=self._headers(token),
            body=None,
        )
        if response.status == 404:
            return ""
        if not 200 <= response.status < 300:
            raise GitHubError(f"GitHub returned status {response.status} for AGENTS.md")
        document = self._object(self._decode(response))
        content = document.get("content")
        encoding = document.get("encoding")
        if not isinstance(content, str) or encoding != "base64":
            raise GitHubError("GitHub returned AGENTS.md without base64 content")
        try:
            raw = base64.b64decode(content)
        except (binascii.Error, ValueError) as error:
            raise GitHubError("GitHub returned AGENTS.md that is not base64") from error
        return raw.decode("utf-8", errors="replace")

    def read(self, reference: WorkItemRef) -> WorkItem:
        token = self._token_text()
        deadline = _deadline(self._timeout)
        document = self._pull_document(reference, deadline=deadline, token=token)
        head = self._head_of(document)
        title = self._field(document, "title")
        state = self._field(document, "state")
        body_value = document.get("body")
        body = "" if body_value is None else str(body_value)
        diff = self._diff(reference, deadline=deadline, token=token)
        checks = self._checks(head, deadline=deadline, token=token)
        closing = _closing_issue(body)
        issue_title = ""
        issue_state = ""
        issue_body = ""
        issue_document = ""
        if closing is not None:
            issue = self._issue_document(closing, deadline=deadline, token=token)
            issue_title = self._field(issue, "title")
            issue_state = self._field(issue, "state")
            issue_body_value = issue.get("body")
            issue_body = "" if issue_body_value is None else str(issue_body_value)
            issue_document = json.dumps(
                {
                    "number": closing,
                    "title": issue_title,
                    "state": issue_state,
                    "body": issue_body,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            criteria = _criteria(issue_body)
            out_of_scope = _out_of_scope(issue_body)
        else:
            criteria = ()
            out_of_scope = ""
        content = {
            "title": title,
            "state": state,
            "body": body,
            "head": head,
            "diff": diff,
            "checks": checks,
            "closing_issue": "" if closing is None else str(closing),
            "issue": issue_document,
            "issue_title": issue_title,
            "issue_state": issue_state,
            "issue_body": issue_body,
            "acceptance_criteria": json.dumps(list(criteria)),
            "out_of_scope": out_of_scope,
            "agents_md": self._agents_md(head, deadline=deadline, token=token),
        }
        return WorkItem(
            reference=reference,
            revision=revision_of(content),
            content=content,
        )

    def list_open_pull_requests(self) -> tuple[WorkItem, ...]:
        token = self._token_text()
        deadline = _deadline(self._timeout)
        url = (
            f"{API_ROOT}/repos/{self._repository}/pulls?state=open&per_page={self._per_page}&page=1"
        )
        items: list[WorkItem] = []
        for entry in self._pages(url, deadline=deadline, token=token):
            if not isinstance(entry, Mapping):
                continue
            number = entry.get("number")
            if not isinstance(number, int):
                raise GitHubError("GitHub returned a pull request without a number")
            items.append(self.read(WorkItemRef(str(number))))
        return tuple(items)

    def _list_reviews(
        self, reference: WorkItemRef, *, deadline: float
    ) -> tuple[list[_Review], bool]:
        token = self._token_text()
        url = (
            f"{API_ROOT}/repos/{self._repository}/pulls/{reference.id}/reviews"
            f"?per_page={self._per_page}&page=1"
        )
        records: list[_Review] = []
        has_note = False
        for entry in self._pages(url, deadline=deadline, token=token):
            if not isinstance(entry, Mapping):
                continue
            user = entry.get("user")
            if not isinstance(user, Mapping) or user.get("login") != self._bot_login:
                continue
            body = entry.get("body")
            if not isinstance(body, str):
                continue
            note = _NOTE_MARKER.search(body)
            if note is not None and note.group("ref") == reference.id:
                has_note = True
            marker = _REVIEW_MARKER.search(body)
            if marker is None or marker.group("ref") != reference.id:
                continue
            flag = marker.group("blocking")
            records.append(
                _Review(
                    round=int(marker.group("round")),
                    head=marker.group("revision"),
                    blocking=_has_blocking(body) if flag is None else flag == "1",
                    submitted_at=_timestamp(entry),
                )
            )
        return records, has_note

    def _commenter_has_write(
        self,
        login: str,
        *,
        deadline: float,
        token: str,
        cache: dict[str, bool],
    ) -> bool:
        cached = cache.get(login)
        if cached is not None:
            return cached
        timeout = self._remaining(deadline)
        url = (
            f"{API_ROOT}/repos/{self._repository}/collaborators/{quote(login, safe='')}/permission"
        )
        try:
            document = self._json("GET", url, timeout=timeout, token=token)
        except GitHubError:
            cache[login] = False
            return False
        allowed = isinstance(document, Mapping) and _has_write(document)
        cache[login] = allowed
        return allowed

    def _grant_count(
        self,
        comments: list[Mapping[str, object]],
        cutoff: str,
        *,
        deadline: float | None = None,
        token: str | None = None,
    ) -> int:
        if deadline is None:
            deadline = _deadline(self._timeout)
        if token is None:
            token = self._token_text()
        cache: dict[str, bool] = {}
        count = 0
        for comment in comments:
            body = comment.get("body")
            if not isinstance(body, str) or body.strip() != "/review":
                continue
            user = comment.get("user")
            login = user.get("login") if isinstance(user, Mapping) else None
            if not isinstance(login, str) or not login or login == self._bot_login:
                continue
            if cutoff and _timestamp(comment) <= cutoff:
                continue
            if not self._commenter_has_write(login, deadline=deadline, token=token, cache=cache):
                continue
            count += 1
        return count

    def _submit_review(
        self, reference: WorkItemRef, body: str, *, deadline: float, token: str
    ) -> None:
        self._json(
            "POST",
            f"{API_ROOT}/repos/{self._repository}/pulls/{reference.id}/reviews",
            timeout=self._remaining(deadline),
            token=token,
            body={"event": "COMMENT", "body": body},
        )

    def _recheck_head(
        self, reference: WorkItemRef, head: str, *, deadline: float, token: str
    ) -> None:
        if self._head_of(self._pull_document(reference, deadline=deadline, token=token)) != head:
            raise StaleError("the pull request head changed before publication")

    def _remember(self, reference: WorkItemRef, head: str, action: str) -> None:
        self._review_actions[(reference.id, head)] = action

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        token = self._token_text()
        if publication.identity != self._bot_login:
            raise DeniedError("the publication identity is not the Reviewer App's bot user")
        findings = _findings(publication.artifact.content)
        reference = publication.item.reference
        head = publication.item.content.get("head")
        if not isinstance(head, str) or not head:
            raise DeniedError("the review work item has no head revision")
        deadline = _deadline(timeout)
        self._recheck_head(reference, head, deadline=deadline, token=token)
        records, has_note = self._list_reviews(reference, deadline=deadline)
        if any(record.head == head for record in records):
            self._remember(reference, head, "existing")
            return PublicationResult(
                key=publication.key,
                revision=publication.item.revision,
                result="existing",
                fence=publication.fence,
            )
        blocking_rows = sorted(
            (record for record in records if record.blocking),
            key=lambda record: (record.submitted_at, record.round),
        )
        allowed = 2
        if len(blocking_rows) >= 2:
            comments = self._comments(reference, deadline=deadline)
            allowed += self._grant_count(
                comments,
                blocking_rows[1].submitted_at,
                deadline=deadline,
                token=token,
            )
        if len(blocking_rows) >= allowed:
            if has_note:
                action = "suppressed"
            else:
                self._recheck_head(reference, head, deadline=deadline, token=token)
                self._submit_review(
                    reference,
                    _format_note(reference.id, head),
                    deadline=deadline,
                    token=token,
                )
                action = "noted"
            self._remember(reference, head, action)
            return PublicationResult(
                key=publication.key,
                revision=publication.item.revision,
                result=action,
                fence=publication.fence,
            )
        next_round = max((record.round for record in records), default=0) + 1
        body = _format_review(findings, reference.id, head, next_round)
        self._recheck_head(reference, head, deadline=deadline, token=token)
        self._submit_review(reference, body, deadline=deadline, token=token)
        self._remember(reference, head, "created")
        return PublicationResult(
            key=publication.key,
            revision=publication.item.revision,
            result="created",
            fence=publication.fence,
        )

    def review_action(self, item: WorkItem) -> str:
        head = item.content.get("head", "")
        cached = self._review_actions.get((item.reference.id, head))
        if cached is not None:
            return cached
        records, has_note = self._list_reviews(item.reference, deadline=_deadline(self._timeout))
        if any(record.head == head for record in records):
            return "existing"
        if has_note:
            return "noted"
        return "none"


GitHubReviewProvider = ReviewProvider
PullRequestProvider = ReviewProvider
