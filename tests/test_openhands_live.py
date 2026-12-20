"""Opt-in live run against an OpenHands server configured by the operator.

The test is marked ``live`` and skipped unless ``OPENHANDS_URL`` and
``OPENHANDS_API_KEY`` are set. Model credentials live inside OpenHands and are
never passed by Greenhouses. The server must have an active agent profile whose
model provider and credentials work (for example the operator's
``greenhouse-triage`` profile); the test uses the active profile and sends the
default absolute workspace directory, and a misconfigured active profile ends
the conversation in ``error`` rather than producing an artifact.
"""

from __future__ import annotations

import os
import time

import pytest

from greenhouses.adapters.openhands import OpenHandsExecutor
from greenhouses.core import (
    ArtifactError,
    ExecutorStatus,
    WorkItem,
    WorkItemRef,
    checked_secret,
    parse_artifact,
    revision_of,
)
from greenhouses.roles.triage import TriageRole

pytestmark = pytest.mark.live

_URL = os.environ.get("OPENHANDS_URL")
_API_KEY = os.environ.get("OPENHANDS_API_KEY")


@pytest.mark.skipif(
    not (_URL and _API_KEY),
    reason="set OPENHANDS_URL and OPENHANDS_API_KEY to run the live OpenHands check",
)
def test_live_openhands_conversation_returns_a_valid_triage_artifact() -> None:
    assert _URL is not None
    assert _API_KEY is not None
    content = {
        "title": "Live triage of one issue",
        "state": "open",
        "labels": "agent-ready",
        "body": "Describe the issue briefly without changing it.",
    }
    item = WorkItem(
        reference=WorkItemRef("17"),
        revision=revision_of(content),
        content=content,
    )
    role = TriageRole()
    executor = OpenHandsExecutor(_URL, checked_secret(_API_KEY), timeout=30.0)
    handle = executor.start(role.build_request(item))
    deadline = time.monotonic() + 300.0
    status = executor.poll(handle)
    while status is ExecutorStatus.RUNNING and time.monotonic() < deadline:
        status = executor.poll(handle)
    if status is not ExecutorStatus.SUCCEEDED:
        if status is ExecutorStatus.RUNNING:
            executor.stop(handle)
        raise AssertionError(f"the live conversation ended {status.value}")
    text = executor.result(handle)
    print(f"live OpenHands final message:\n{text}")
    try:
        artifact = parse_artifact(text)
    except ArtifactError as error:
        raise AssertionError(f"the live final message is not a valid artifact: {error}") from error
    role.validate(item, artifact)
