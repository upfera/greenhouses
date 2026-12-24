"""GitHub implementation: approval checks, credential-free workspace and publication.

The provider reads an open issue only when an unedited comment
``/approve <revision-prefix>`` from a user with write, maintain or admin
permission matches the issue's current revision. It hands the execution a clean
clone whose remote and config hold no credential, validates the implement
artifact, applies its patch on ``greenhouses/issue-<number>`` in a separate clean
clone and pushes with the installation token only in that push command's
environment. It opens at most one pull request per issue and reuses an existing
branch.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Final
from urllib.parse import quote

from greenhouses.adapters import http
from greenhouses.adapters.process import run_command
from greenhouses.core import (
    ArtifactError,
    DeniedError,
    Publication,
    PublicationResult,
    SecretValue,
    WorkItem,
    WorkItemRef,
    is_format_patch,
    revision_of,
    touches_prefix,
    valid_title,
)

from . import API_ROOT, GitHubError, GitHubProvider, HttpRequest
from .git import CommandRunner, CommitSpec, GitWorkspace
from .review import _has_write

_APPROVE: Final = re.compile(r"^/approve\s+([0-9a-fA-F]{12,})$")
_MARKER: Final = re.compile(
    r"(?:^|\n)<!-- greenhouses:implement ref=(?P<ref>\S+) "
    r"revision=(?P<revision>\S+) fence=(?P<fence>\d+) -->\s*\Z"
)


def _time_left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if not 0 < remaining < float("inf"):
        raise GitHubError("the GitHub request deadline is spent")
    return remaining


def _marker_text(reference: str, revision: str, fence: int) -> str:
    return f"<!-- greenhouses:implement ref={reference} revision={revision} fence={fence} -->"


def _parse_marker(body: str) -> tuple[str, str, int] | None:
    match = _MARKER.search(body)
    if match is None:
        return None
    return match.group("ref"), match.group("revision"), int(match.group("fence"))


def _edited(comment: Mapping[str, object]) -> bool:
    created = comment.get("created_at")
    updated = comment.get("updated_at")
    return isinstance(created, str) and isinstance(updated, str) and created != updated


def _login(comment: Mapping[str, object]) -> str | None:
    user = comment.get("user")
    if not isinstance(user, Mapping):
        return None
    login = user.get("login")
    return login if isinstance(login, str) and login else None


def _closes(body: str, reference: str) -> bool:
    return re.search(rf"\bcloses?\s+#{re.escape(reference)}\b", body, re.IGNORECASE) is not None


def _pr_body(body: str, reference: str, revision: str, fence: int) -> str:
    text = body.rstrip()
    if not _closes(text, reference):
        text = f"{text}\n\nCloses #{reference}"
    return f"{text}\n\n{_marker_text(reference, revision, fence)}"


def _require_open_pull(document: Mapping[str, object]) -> None:
    """Deny updating a closed or merged pull request; one issue has one open pull."""
    if document.get("merged") is True:
        raise DeniedError("the issue's pull request is already merged")
    if document.get("state") != "open":
        raise DeniedError("the issue's pull request is closed")


class ImplementProvider(GitHubProvider):
    """Reads approved issues, prepares a clean clone and publishes one pull request."""

    def __init__(  # noqa: PLR0913 - mirrors the base provider plus git options
        self,
        *,
        repository: str,
        app_id: str,
        private_key: SecretValue,
        request: HttpRequest = http.request,
        timeout: float = http.DEFAULT_TIMEOUT,
        per_page: int = 100,
        workspace_root: str | Path | None = None,
        git_runner: CommandRunner | None = None,
        remote_url: str | None = None,
        git_timeout: float = 60.0,
    ) -> None:
        super().__init__(
            repository=repository,
            app_id=app_id,
            private_key=private_key,
            request=request,
            timeout=timeout,
            per_page=per_page,
        )
        self._repository_name = repository
        self._trusted_origin = f"https://github.com/{repository}.git"
        self._remote_url = self._trusted_origin if remote_url is None else remote_url
        self._workspace_root = None if workspace_root is None else Path(workspace_root)
        self._owns_workspace_root = False
        self._workspaces: dict[str, Path] = {}
        self._git_runner = git_runner
        self._git_timeout = git_timeout
        self._tools: GitWorkspace | None = None
        self._actions: dict[tuple[str, str], str] = {}

    def _git(self) -> GitWorkspace:
        if self._tools is None:
            if not self._bot_login:
                raise GitHubError("authenticate before using the provider")
            runner = run_command if self._git_runner is None else self._git_runner
            self._tools = GitWorkspace(
                remote_url=self._remote_url,
                trusted_origin=self._trusted_origin,
                bot_login=self._bot_login,
                app_id=self._app_id,
                timeout=self._git_timeout,
                runner=runner,
                signing_key=self._private_key,
            )
        return self._tools

    def _root(self) -> Path:
        if self._workspace_root is None:
            self._workspace_root = Path(tempfile.mkdtemp(prefix="greenhouses-workspace-"))
            self._owns_workspace_root = True
        else:
            self._workspace_root.mkdir(parents=True, exist_ok=True)
        return self._workspace_root

    def _secret(self) -> SecretValue:
        if self._token is None:
            raise GitHubError("authenticate before using the provider")
        return self._token

    def _login_has_write(self, login: str, *, deadline: float, cache: dict[str, bool]) -> bool:
        cached = cache.get(login)
        if cached is not None:
            return cached
        timeout = _time_left(deadline)
        url = (
            f"{API_ROOT}/repos/{self._repository_name}/collaborators/"
            f"{quote(login, safe='')}/permission"
        )
        try:
            document = self._json("GET", url, timeout=timeout, token=self._token_text())
        except GitHubError:
            cache[login] = False
            return False
        allowed = isinstance(document, Mapping) and _has_write(document)
        cache[login] = allowed
        return allowed

    def _require_approval(self, reference: WorkItemRef, revision: str, *, deadline: float) -> None:
        cache: dict[str, bool] = {}
        reason = "the issue has no approval comment"
        for comment in self._comments(reference, deadline=deadline):
            body = comment.get("body")
            if not isinstance(body, str) or not body.strip().startswith("/approve"):
                continue
            match = _APPROVE.fullmatch(body.strip())
            if match is None:
                reason = "the approval command is malformed"
                continue
            if _edited(comment):
                reason = "the approval comment was edited"
                continue
            login = _login(comment)
            if login is None or login == self._bot_login:
                continue
            if not revision.startswith(match.group(1).lower()):
                reason = "the approval does not match the issue revision"
                continue
            if not self._login_has_write(login, deadline=deadline, cache=cache):
                reason = "the approver does not have write permission"
                continue
            return
        raise DeniedError(reason)

    def read(self, reference: WorkItemRef) -> WorkItem:
        item = super().read(reference)
        deadline = time.monotonic() + self._timeout
        self._require_approval(reference, item.revision, deadline=deadline)
        return item

    def approval_occurrence(self, reference: WorkItemRef) -> str:
        """Return a stable fingerprint of the issue's approval commands, or ``""``.

        A revision does not change when someone adds or edits a comment, so the
        scan uses this fingerprint as the occurrence identity of a run after a
        denied result. The same approval comments keep the same occurrence, so a
        repeat scan stays idempotent; a new or edited approval changes it, so the
        next scan checks approval again.
        """
        deadline = time.monotonic() + self._timeout
        cache: dict[str, bool] = {}
        canonical: dict[str, str] = {"reference": reference.id}
        count = 0
        for comment in self._comments(reference, deadline=deadline):
            body = comment.get("body")
            if not isinstance(body, str) or not body.strip().startswith("/approve"):
                continue
            login = _login(comment)
            if login is None or login == self._bot_login:
                continue
            fields = [
                str(comment.get("id", "")),
                body,
                str(comment.get("created_at", "")),
                str(comment.get("updated_at", "")),
                login,
                "1" if self._login_has_write(login, deadline=deadline, cache=cache) else "0",
            ]
            canonical[f"comment-{count}"] = json.dumps(fields, separators=(",", ":"))
            count += 1
        if count == 0:
            return ""
        return revision_of(canonical)

    def prepare_workspace(self, reference: WorkItemRef) -> Path:
        """Clone a fresh credential-free execution workspace for ``reference``."""
        destination = self._root() / f"issue-{reference.id}"
        self._git().remove(destination)
        deadline = time.monotonic() + self._git_timeout
        return self._git().clone(destination, token=self._secret(), deadline=deadline)

    def workspace_path(self, reference: WorkItemRef) -> str:
        """Return the prepared execution workspace, cloning it on first use."""
        cached = self._workspaces.get(reference.id)
        if cached is not None:
            return str(cached)
        path = self.prepare_workspace(reference)
        self._workspaces[reference.id] = path
        return str(path)

    def release_workspace(self, reference: WorkItemRef) -> None:
        """Remove the execution clone for ``reference`` and drop it from the cache."""
        cached = self._workspaces.pop(reference.id, None)
        paths: set[Path] = set()
        if cached is not None:
            paths.add(Path(cached))
        if self._workspace_root is not None:
            paths.add(self._workspace_root / f"issue-{reference.id}")
        for path in paths:
            shutil.rmtree(path, ignore_errors=True)
        root = self._workspace_root
        if self._owns_workspace_root and root is not None:
            with contextlib.suppress(OSError):
                root.rmdir()
            if not root.exists():
                self._workspace_root = None
                self._owns_workspace_root = False

    def _pull_for_branch(
        self, branch: str, *, deadline: float
    ) -> tuple[Mapping[str, object], int] | None:
        token = self._token_text()
        owner = self._repository_name.split("/")[0]
        head = quote(f"{owner}:{branch}", safe="")
        url = (
            f"{API_ROOT}/repos/{self._repository_name}/pulls"
            f"?state=all&head={head}&per_page={self._per_page}&page=1"
        )
        for entry in self._pages(url, deadline=deadline, token=token):
            if not isinstance(entry, Mapping):
                continue
            head_document = entry.get("head")
            if isinstance(head_document, Mapping):
                ref = head_document.get("ref")
                if isinstance(ref, str) and ref != branch:
                    continue
            number = entry.get("number")
            if isinstance(number, int):
                return entry, number
        return None

    def _clone_supervisor(self, workdir: Path, deadline: float) -> Path:
        destination = workdir / "repo"
        return self._git().clone(destination, token=self._secret(), deadline=deadline)

    def _verify_existing_branch(self, branch: str, *, deadline: float) -> str:
        workdir = Path(tempfile.mkdtemp(prefix="greenhouses-supervisor-"))
        try:
            repository = self._clone_supervisor(workdir, deadline)
            tools = self._git()
            default = tools.default_branch(repository, deadline=deadline)
            if branch == default:
                raise DeniedError("refusing to publish to the default branch")
            if tools.remote_branch_exists(repository, branch, deadline=deadline):
                tools.check_branch_authors(
                    repository,
                    branch=branch,
                    default_branch=default,
                    deadline=deadline,
                )
            return default
        finally:
            self._git().remove(workdir)

    def _publish_branch(
        self,
        *,
        branch: str,
        title: str,
        patch: str,
        revision: str,
        issue: str,
        deadline: float,
    ) -> str:
        workdir = Path(tempfile.mkdtemp(prefix="greenhouses-supervisor-"))
        try:
            repository = self._clone_supervisor(workdir, deadline)
            tools = self._git()
            default = tools.default_branch(repository, deadline=deadline)
            if branch == default:
                raise DeniedError("refusing to publish to the default branch")
            remote_exists = tools.remote_branch_exists(repository, branch, deadline=deadline)
            if remote_exists:
                tools.check_branch_authors(
                    repository,
                    branch=branch,
                    default_branch=default,
                    deadline=deadline,
                )
                if tools.branch_revision(repository, branch=branch, deadline=deadline) == revision:
                    return default
            tools.checkout(repository, branch=branch, remote=remote_exists, deadline=deadline)
            tools.apply_and_commit(
                repository,
                spec=CommitSpec(
                    branch=branch,
                    title=title,
                    patch=patch,
                    revision=revision,
                    issue=issue,
                    base=default,
                ),
                deadline=deadline,
            )
            tools.push(repository, branch=branch, token=self._secret(), deadline=deadline)
            return default
        finally:
            self._git().remove(workdir)

    def _create_pull(
        self,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
        deadline: float,
    ) -> None:
        self._json(
            "POST",
            f"{API_ROOT}/repos/{self._repository_name}/pulls",
            timeout=_time_left(deadline),
            token=self._token_text(),
            body={"title": title, "body": body, "head": head, "base": base},
        )

    def _update_pull(self, number: int, *, title: str, body: str, deadline: float) -> None:
        self._json(
            "PATCH",
            f"{API_ROOT}/repos/{self._repository_name}/pulls/{number}",
            timeout=_time_left(deadline),
            token=self._token_text(),
            body={"title": title, "body": body},
        )

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        self._token_text()
        if publication.identity != self._bot_login:
            raise DeniedError("the publication identity is not the Developer App's bot user")
        content = publication.artifact.content
        title = content.get("title")
        body = content.get("body")
        patch = content.get("patch")
        if not isinstance(title, str) or not isinstance(body, str) or not isinstance(patch, str):
            raise DeniedError("the implement artifact is missing title, body or patch")
        if not valid_title(title):
            raise ArtifactError("the pull-request title is not a Conventional Commit")
        if not is_format_patch(patch):
            raise ArtifactError("the patch is not in git format-patch form")
        if touches_prefix(patch, ".github"):
            raise ArtifactError("the patch touches .github/")
        reference = publication.item.reference
        revision = publication.item.revision
        branch = f"greenhouses/issue-{reference.id}"
        deadline = time.monotonic() + timeout
        existing = self._pull_for_branch(branch, deadline=deadline)
        if existing is not None:
            document, number = existing
            _require_open_pull(document)
            raw_body = document.get("body")
            marker = _parse_marker(raw_body if isinstance(raw_body, str) else "")
            if marker is not None and marker[0] == reference.id and marker[1] == revision:
                self._verify_existing_branch(branch, deadline=deadline)
                self._actions[(reference.id, revision)] = "existing"
                return PublicationResult(
                    key=publication.key,
                    revision=revision,
                    result="existing",
                    fence=publication.fence,
                )
        final_body = _pr_body(body, reference.id, revision, publication.fence)
        default = self._publish_branch(
            branch=branch,
            title=title,
            patch=patch,
            revision=revision,
            issue=reference.id,
            deadline=deadline,
        )
        if existing is None:
            self._create_pull(
                title=title,
                body=final_body,
                head=branch,
                base=default,
                deadline=deadline,
            )
            action = "created"
        else:
            self._update_pull(number, title=title, body=final_body, deadline=deadline)
            action = "updated"
        self._actions[(reference.id, revision)] = action
        return PublicationResult(
            key=publication.key,
            revision=revision,
            result=action,
            fence=publication.fence,
        )

    def implement_action(self, item: WorkItem) -> str:
        revision = item.revision
        cached = self._actions.get((item.reference.id, revision))
        if cached is not None:
            return cached
        branch = f"greenhouses/issue-{item.reference.id}"
        existing = self._pull_for_branch(branch, deadline=time.monotonic() + self._timeout)
        if existing is None:
            return "created"
        raw_body = existing[0].get("body")
        marker = _parse_marker(raw_body if isinstance(raw_body, str) else "")
        if marker is not None and marker[0] == item.reference.id and marker[1] == revision:
            return "existing"
        return "updated"
