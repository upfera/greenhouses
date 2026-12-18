"""The real process executor in a scan: isolation, timeout and continuation."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from triage_support import make_config, private_key_text, write_key

from greenhouses.adapters import http
from greenhouses.cli import scan_triage
from greenhouses.fakes import FakeClock, FakeExecutor, FakeGitHub

CAPTURE_SCRIPT = """
import json
import os
import sys

raw = sys.stdin.read()
request = json.loads(raw)
snapshot = request["snapshot"]
artifact = {
    "version": "1",
    "summary": "triage",
    "content": {
        "ref": snapshot["ref"],
        "revision": snapshot["revision"],
        "comment": "comment for issue " + snapshot["ref"],
    },
}
with open(os.environ["CAPTURE_PATH"], "w", encoding="utf-8") as handle:
    json.dump({"argv": sys.argv, "env": dict(os.environ), "stdin": raw}, handle)
print(json.dumps(artifact))
"""

SLEEP_SCRIPT = """
import json
import sys
import time

request = json.loads(sys.stdin.read())
snapshot = request["snapshot"]
if snapshot["ref"] == "1":
    time.sleep(5)
print(json.dumps({
    "version": "1",
    "summary": "triage",
    "content": {
        "ref": snapshot["ref"],
        "revision": snapshot["revision"],
        "comment": "comment for issue " + snapshot["ref"],
    },
}))
"""


def test_executor_never_sees_the_app_key_its_path_or_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    script = tmp_path / "executor.py"
    script.write_text(CAPTURE_SCRIPT, encoding="utf-8")
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("CAPTURE_PATH", str(capture))
    parent_secret = "-".join(("parent", "secret", "must", "not", "pass"))
    monkeypatch.setenv("PARENT_" + "SECRET", parent_secret)
    config = make_config(
        tmp_path,
        fake,
        executor_command=(sys.executable, str(script)),
        executor_env=("CAPTURE_PATH", "APP_PRIVATE_KEY", "APP_PRIVATE_KEY_PATH", "APP_TOKEN"),
    )
    key_path = write_key(tmp_path)
    monkeypatch.setenv("APP_PRIVATE_KEY", private_key_text())
    monkeypatch.setenv("APP_PRIVATE_KEY_PATH", str(key_path))
    monkeypatch.setenv("APP_TOKEN", fake.token)
    lines = scan_triage(config, http_request=fake.request)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "created")
    ]
    captured = json.loads(capture.read_text(encoding="utf-8"))
    blob = json.dumps(captured)
    assert private_key_text() not in blob
    assert str(key_path) not in blob
    assert str(config.private_key_path) not in blob
    assert fake.token not in blob
    assert parent_secret not in blob
    assert "PARENT_SECRET" not in captured["env"]
    assert not {
        "APP_PRIVATE_KEY",
        "APP_PRIVATE_KEY_PATH",
        "APP_TOKEN",
    } & set(captured["env"])
    assert set(captured["env"]) - {"LC_CTYPE"} <= {"PATH", "CAPTURE_PATH"}
    assert captured["env"]["CAPTURE_PATH"] == str(capture)
    request = json.loads(captured["stdin"])
    assert request["snapshot"]["ref"] == "1"
    assert request["grants"] == {}


@pytest.mark.parametrize("target", ["key", "key-path", "resolved-key-path", "token"])
def test_executor_command_carrying_credential_material_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    script = tmp_path / "executor.py"
    script.write_text(CAPTURE_SCRIPT, encoding="utf-8")
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("CAPTURE_PATH", str(capture))
    config = make_config(
        tmp_path,
        fake,
        executor_command=(sys.executable, str(script)),
        executor_env=("CAPTURE_PATH",),
    )
    needles = {
        "key": private_key_text(),
        "key-path": config.private_key_path,
        "resolved-key-path": str(Path(config.private_key_path).resolve()),
        "token": fake.token,
    }
    config = replace(
        config,
        executor_command=(*config.executor_command, needles[target]),
    )
    lines = scan_triage(config, http_request=fake.request)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert not capture.exists()
    assert fake.issue_comments(1) == []


@pytest.mark.parametrize("where", ["title", "body", "labels"])
def test_issue_content_carrying_the_token_never_reaches_executor_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    token = "-".join(("installation", "token", "material"))
    fake = FakeGitHub(token=token)
    if where == "title":
        fake.add_issue(1, title=f"Issue 1 {token}")
    elif where == "body":
        fake.add_issue(1, body=f"the token is {token}, repeated: {token}")
    else:
        fake.add_issue(1, labels=(token, "agent-ready"))
    script = tmp_path / "executor.py"
    script.write_text(CAPTURE_SCRIPT, encoding="utf-8")
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("CAPTURE_PATH", str(capture))
    config = make_config(
        tmp_path,
        fake,
        executor_command=(sys.executable, str(script)),
        executor_env=("CAPTURE_PATH",),
    )
    lines = scan_triage(config, http_request=fake.request)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert not capture.exists()
    assert fake.issue_comments(1) == []


def test_scan_triage_uses_the_default_http_request_when_none_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = make_config(tmp_path, fake)
    monkeypatch.setattr(http, "request", fake.request)
    lines = scan_triage(
        config,
        executor=FakeExecutor(),
        clock=FakeClock(step=0.01),
    )
    assert [(line.reference, line.outcome) for line in lines] == [("1", "published")]


def test_process_timeout_ends_that_issue_failed_and_scan_continues(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Slow")
    fake.add_issue(2, title="Fast")
    script = tmp_path / "executor.py"
    script.write_text(SLEEP_SCRIPT, encoding="utf-8")
    config = make_config(
        tmp_path,
        fake,
        executor_command=(sys.executable, str(script)),
        timeout=0.2,
    )
    lines = scan_triage(config, http_request=fake.request)
    assert [(line.reference, line.outcome) for line in lines] == [
        ("1", "failed"),
        ("2", "published"),
    ]
    assert fake.issue_comments(1) == []
    assert len(fake.issue_comments(2)) == 1
