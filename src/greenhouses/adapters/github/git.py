"""Git commands for the supervisor's clones and branches.

Every command receives an explicit, minimal environment. The installation token
is placed only in the environment of the clone and push commands, never in an
argument or a repository config file, and credential helpers are disabled. The
supervisor never force-pushes, pushes to the default branch or merges.
"""

from __future__ import annotations

import hmac
import os
import re
import shutil
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol
from urllib.parse import urlsplit

from greenhouses.adapters.process import CommandResult, ProcessError, run_command
from greenhouses.core import ArtifactError, DeniedError, SecretValue, revision_of

_REVISION_TRAILER: Final = re.compile(r"^Greenhouses-Revision: (\S+)\s*$", re.MULTILINE)
_ISSUE_TRAILER: Final = re.compile(r"^Greenhouses-Issue: #(\S+)\s*$", re.MULTILINE)
_SIGNATURE_TRAILER: Final = re.compile(r"^Greenhouses-Signature: ([0-9a-f]{64})\s*$", re.MULTILINE)


@dataclass(frozen=True)
class CommitSpec:
    """The commit one applied patch becomes on the issue branch."""

    branch: str
    title: str
    patch: str
    revision: str
    issue: str
    base: str = "HEAD"


class GitError(Exception):
    """A git command failed or the repository is not in the expected state."""


class CommandRunner(Protocol):
    """One process command callable, with an explicit environment."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
    ) -> CommandResult: ...


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if not 0 < remaining < float("inf"):
        raise GitError("the git command deadline is spent")
    return remaining


def remote_accepts_token(remote_url: str, *, trusted_origin: str) -> bool:
    """Validate a remote URL and return whether it is the trusted repository origin.

    Only the trusted HTTPS origin may receive the installation token. Local
    absolute paths and ``file://`` URLs are accepted as token-free test remotes.
    Userinfo, non-TLS schemes and any other host or path are rejected.
    """
    if not remote_url:
        raise GitError("the remote URL is empty")
    parts = urlsplit(remote_url)
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise GitError("the remote URL must not contain userinfo")
    if parts.scheme == "" and remote_url.startswith("/"):
        return False
    if (
        parts.scheme == "file"
        and parts.netloc in ("", "localhost")
        and not parts.query
        and not parts.fragment
    ):
        return False
    trusted = urlsplit(trusted_origin)
    if (
        parts.scheme != "https"
        or parts.hostname != trusted.hostname
        or parts.port != trusted.port
        or parts.path not in (trusted.path, trusted.path.removesuffix(".git"))
        or parts.query
        or parts.fragment
    ):
        raise GitError("the remote URL is not the trusted repository origin")
    return True


class GitWorkspace:
    """Clones, applies patches and pushes branches under the App identity."""

    def __init__(  # noqa: PLR0913 - the keyword arguments are independent git options
        self,
        *,
        remote_url: str,
        trusted_origin: str,
        bot_login: str,
        app_id: str,
        signing_key: SecretValue,
        timeout: float = 60.0,
        runner: CommandRunner = run_command,
    ) -> None:
        self._remote_url = remote_url
        self._token_remote = remote_accepts_token(remote_url, trusted_origin=trusted_origin)
        self._bot_login = bot_login
        self._bot_email = f"{app_id}+{bot_login}@users.noreply.github.com"
        self._signing_key = signing_key
        self._timeout = timeout
        self._runner = runner

    @property
    def bot_email(self) -> str:
        return self._bot_email

    def _environment(self, cwd: Path, token: SecretValue | None) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(cwd),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "LC_ALL": "C",
        }
        entries: list[tuple[str, str]] = [("credential.helper", "")]
        if token is not None:
            entries.append(("http.extraheader", f"Authorization: Bearer {token.reveal()}"))
        env["GIT_CONFIG_COUNT"] = str(len(entries))
        for index, (key, value) in enumerate(entries):
            env[f"GIT_CONFIG_KEY_{index}"] = key
            env[f"GIT_CONFIG_VALUE_{index}"] = value
        return env

    def _git(
        self,
        arguments: Sequence[str],
        *,
        cwd: Path,
        deadline: float,
        token: SecretValue | None = None,
        input_text: str | None = None,
        check: bool = True,
    ) -> CommandResult:
        effective = token if self._token_remote else None
        try:
            result = self._runner(
                ["git", *arguments],
                timeout=_remaining(deadline),
                cwd=str(cwd),
                env=self._environment(cwd, effective),
                input_text=input_text,
            )
        except ProcessError as error:
            raise GitError(str(error)) from error
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise GitError(f"git {arguments[0]} failed: {detail}")
        return result

    def clone(self, destination: Path, *, token: SecretValue, deadline: float) -> Path:
        """Clone the clean remote URL into ``destination`` with the token in env only."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._git(
            ["clone", "--no-tags", self._remote_url, str(destination)],
            cwd=destination.parent,
            deadline=deadline,
            token=token,
        )
        return destination

    def default_branch(self, repository: Path, *, deadline: float) -> str:
        """Return the branch the clone has checked out as its default."""
        result = self._git(["symbolic-ref", "--short", "HEAD"], cwd=repository, deadline=deadline)
        branch = result.stdout.strip()
        if not branch:
            raise GitError("the clone has no default branch")
        return branch

    def remote_branch_exists(self, repository: Path, branch: str, *, deadline: float) -> bool:
        result = self._git(
            ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"],
            cwd=repository,
            deadline=deadline,
            check=False,
        )
        return result.returncode == 0

    def _signature(
        self,
        *,
        tree: str,
        parents: str,
        title: str,
        revision: str,
        issue: str,
        branch: str,
    ) -> str:
        payload = revision_of(
            {
                "branch": branch,
                "issue": issue,
                "parents": parents,
                "revision": revision,
                "title": title,
                "tree": tree,
            }
        )
        return hmac.new(
            self._signing_key.reveal().encode("utf-8"),
            payload.encode("utf-8"),
            "sha256",
        ).hexdigest()

    def _attributable(self, *, body: str, tree: str, parents: str, branch: str) -> bool:
        revision = _REVISION_TRAILER.search(body)
        issue = _ISSUE_TRAILER.search(body)
        signature = _SIGNATURE_TRAILER.search(body)
        if revision is None or issue is None or signature is None:
            return False
        expected = self._signature(
            tree=tree,
            parents=parents,
            title=body.partition("\n")[0],
            revision=revision.group(1),
            issue=issue.group(1),
            branch=branch,
        )
        return hmac.compare_digest(signature.group(1), expected)

    def check_branch_authors(
        self,
        repository: Path,
        *,
        branch: str,
        default_branch: str,
        deadline: float,
    ) -> None:
        """Deny a branch carrying any commit not attributable to the Developer App.

        Author name and email are forgeable by anyone who can push, so they are
        only the first check. Every commit must also carry the supervisor's HMAC
        attestation over its tree, parent, title, revision, issue and branch,
        keyed with the App private key that never leaves the supervisor.
        """
        result = self._git(
            ["rev-list", f"origin/{default_branch}..refs/remotes/origin/{branch}"],
            cwd=repository,
            deadline=deadline,
        )
        for commit in result.stdout.split():
            detail = self._git(
                ["show", "-s", "--format=%an%x00%ae%x00%T%x00%P%x00%B", commit],
                cwd=repository,
                deadline=deadline,
            ).stdout
            parts = detail.split("\0", 4)
            if len(parts) != 5:  # pragma: no cover - git's format always emits five fields
                raise GitError("git returned a malformed commit")
            name, email, tree, parents, body = parts
            if name != self._bot_login or email != self._bot_email:
                raise DeniedError("the branch carries a commit by another author")
            if not self._attributable(body=body, tree=tree, parents=parents, branch=branch):
                raise DeniedError(
                    "the branch carries a commit that is not attributable to the Developer App"
                )

    def branch_revision(self, repository: Path, *, branch: str, deadline: float) -> str | None:
        """Return the revision trailer of the remote branch head, if any."""
        result = self._git(
            ["log", "-1", "--format=%B", f"refs/remotes/origin/{branch}"],
            cwd=repository,
            deadline=deadline,
        )
        match = _REVISION_TRAILER.search(result.stdout)
        return None if match is None else match.group(1)

    def checkout(self, repository: Path, *, branch: str, remote: bool, deadline: float) -> None:
        target = f"refs/remotes/origin/{branch}" if remote else "HEAD"
        self._git(["checkout", "-B", branch, target], cwd=repository, deadline=deadline)

    def _index_entry_mode(self, repository: Path, path: str, *, deadline: float) -> str | None:
        """Return the index mode of the exact ``path``, or ``None`` when absent or a tree."""
        result = self._git(
            ["ls-files", "--stage", "-z", "--", f":(literal){path}"],
            cwd=repository,
            deadline=deadline,
        )
        for entry in result.stdout.split("\0"):
            meta, separator, entry_path = entry.partition("\t")
            if separator and entry_path == path:
                return meta.split(" ", 1)[0]
        return None

    def _index_has_path(self, repository: Path, path: str, *, deadline: float) -> bool:
        """Return whether the index holds ``path`` itself or any path under it."""
        result = self._git(
            ["ls-files", "-z", "--", f":(literal){path}"],
            cwd=repository,
            deadline=deadline,
        )
        return bool(result.stdout.strip("\0"))

    def _clear_conflicts(self, repository: Path, path: str, *, deadline: float) -> None:
        """Remove index entries that would collide with writing ``path`` as a file.

        A branch may hold a file where the patch now has a directory (an ancestor
        of ``path``), or a directory where the patch now has a file (``path``
        itself and its descendants). Both must be removed before restoring the
        patch result.
        """
        parts = path.split("/")
        for index in range(1, len(parts)):
            ancestor = "/".join(parts[:index])
            if self._index_entry_mode(repository, ancestor, deadline=deadline) is not None:
                self._git(
                    ["rm", "-f", "--", f":(literal){ancestor}"],
                    cwd=repository,
                    deadline=deadline,
                )
        if self._index_has_path(repository, path, deadline=deadline):
            self._git(
                ["rm", "-r", "-f", "--", f":(literal){path}"],
                cwd=repository,
                deadline=deadline,
            )

    def _overlay_patch(
        self, repository: Path, *, base: str, new_tree: str, deadline: float
    ) -> None:
        """Stage the patch's result over the branch while keeping its other paths."""
        self._git(["read-tree", "--reset", "-u", "HEAD"], cwd=repository, deadline=deadline)
        changed = self._git(
            ["diff-tree", "-r", "--no-renames", "--name-status", "-z", base, new_tree],
            cwd=repository,
            deadline=deadline,
        ).stdout
        entries = changed.split("\0")
        for status, path in zip(entries[0::2], entries[1::2], strict=False):
            if status == "D":
                if self._index_entry_mode(repository, path, deadline=deadline) is not None:
                    self._git(
                        ["rm", "-f", "--", f":(literal){path}"],
                        cwd=repository,
                        deadline=deadline,
                    )
                continue
            self._clear_conflicts(repository, path, deadline=deadline)
            self._git(
                [
                    "restore",
                    "--source",
                    new_tree,
                    "--staged",
                    "--worktree",
                    "--",
                    f":(literal){path}",
                ],
                cwd=repository,
                deadline=deadline,
            )

    def apply_and_commit(self, repository: Path, *, spec: CommitSpec, deadline: float) -> None:
        """Check and apply ``spec.patch`` against its base, then commit it as the App.

        The execution patch is always generated against the default branch, so
        the working tree is reset to ``spec.base`` before applying it. Its
        resulting paths are then staged over the issue branch head, so a newer
        revision overwrites paths an earlier revision committed while other
        branch paths stay in place.
        """
        self._git(["read-tree", "--reset", "-u", spec.base], cwd=repository, deadline=deadline)
        checked = self._git(
            ["apply", "--check", "-"],
            cwd=repository,
            deadline=deadline,
            input_text=spec.patch,
            check=False,
        )
        if checked.returncode != 0:
            raise ArtifactError("the patch does not apply cleanly")
        self._git(
            ["apply", "-"],
            cwd=repository,
            deadline=deadline,
            input_text=spec.patch,
        )
        self._git(["add", "-A"], cwd=repository, deadline=deadline)
        new_tree = self._git(["write-tree"], cwd=repository, deadline=deadline).stdout.strip()
        self._overlay_patch(repository, base=spec.base, new_tree=new_tree, deadline=deadline)
        staged = self._git(
            ["diff", "--cached", "--quiet"],
            cwd=repository,
            deadline=deadline,
            check=False,
        )
        if staged.returncode == 0:
            raise ArtifactError("the patch changes nothing")
        if staged.returncode != 1:
            raise GitError("git could not inspect the staged changes")
        tree = self._git(["write-tree"], cwd=repository, deadline=deadline).stdout.strip()
        parent = self._git(["rev-parse", "HEAD"], cwd=repository, deadline=deadline).stdout.strip()
        signature = self._signature(
            tree=tree,
            parents=parent,
            title=spec.title,
            revision=spec.revision,
            issue=spec.issue,
            branch=spec.branch,
        )
        self._git(
            [
                "-c",
                f"user.name={self._bot_login}",
                "-c",
                f"user.email={self._bot_email}",
                "commit",
                "--no-gpg-sign",
                "--cleanup=verbatim",
                "-m",
                spec.title,
                "-m",
                (
                    f"Greenhouses-Revision: {spec.revision}\n"
                    f"Greenhouses-Issue: #{spec.issue}\n"
                    f"Greenhouses-Signature: {signature}"
                ),
            ],
            cwd=repository,
            deadline=deadline,
        )
        current = self._git(
            ["rev-parse", "--abbrev-ref", "HEAD"], cwd=repository, deadline=deadline
        )
        if current.stdout.strip() != spec.branch:  # pragma: no cover - checkout chose the branch
            raise GitError("the commit was not made on the issue branch")

    def push(
        self,
        repository: Path,
        *,
        branch: str,
        token: SecretValue,
        deadline: float,
    ) -> None:
        """Push ``branch`` to its own ref with the token in env only, never forcing."""
        if branch.startswith("refs/") or ":" in branch or branch.startswith("-"):
            raise GitError("the branch name is not a plain branch")
        self._git(
            [
                "push",
                "origin",
                f"refs/heads/{branch}:refs/heads/{branch}",
            ],
            cwd=repository,
            deadline=deadline,
            token=token,
        )

    def remove(self, path: Path) -> None:
        shutil.rmtree(path, ignore_errors=True)
