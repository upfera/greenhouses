"""Opt-in live review against a real test repository and Reviewer App.

The test is marked ``live`` and skipped unless the Reviewer App, repository,
private key path and pull-request number are supplied. It publishes one review
under the App's bot user, prints its author and hidden marker, then publishes the
same head again and checks that nothing new was written.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from greenhouses.adapters.github import API_ROOT, ReviewProvider
from greenhouses.core import (
    Publication,
    ResultArtifact,
    WorkItemRef,
    checked_secret,
    revision_of,
)

pytestmark = pytest.mark.live

_REPOSITORY = os.environ.get("GREENHOUSES_REVIEW_REPOSITORY")
_APP_ID = os.environ.get("GREENHOUSES_REVIEW_APP_ID")
_KEY_PATH = os.environ.get("GREENHOUSES_REVIEW_PRIVATE_KEY_PATH")
_PULL_REQUEST = os.environ.get("GREENHOUSES_REVIEW_PR")


@pytest.mark.skipif(
    not (_REPOSITORY and _APP_ID and _KEY_PATH and _PULL_REQUEST),
    reason=(
        "set GREENHOUSES_REVIEW_REPOSITORY, GREENHOUSES_REVIEW_APP_ID, "
        "GREENHOUSES_REVIEW_PRIVATE_KEY_PATH and GREENHOUSES_REVIEW_PR to run "
        "the live review check"
    ),
)
def test_live_review_author_marker_and_second_run_writes_nothing() -> None:
    assert _REPOSITORY is not None
    assert _APP_ID is not None
    assert _KEY_PATH is not None
    assert _PULL_REQUEST is not None
    private_key = checked_secret(Path(_KEY_PATH).read_text(encoding="utf-8"))
    provider = ReviewProvider(
        repository=_REPOSITORY,
        app_id=_APP_ID,
        private_key=private_key,
    )
    token = provider.authenticate()
    item = provider.read(WorkItemRef(_PULL_REQUEST))
    head = item.content["head"]
    artifact = ResultArtifact(
        version="1",
        summary="review",
        content={
            "ref": _PULL_REQUEST,
            "revision": item.revision,
            "findings": json.dumps([]),
        },
    )
    publication = Publication.for_item(
        operation="review",
        item=item,
        identity=provider.bot_login,
        artifact=artifact,
        fence=1,
    )
    first = provider.publish(publication, timeout=30.0)
    review_url = f"{API_ROOT}/repos/{_REPOSITORY}/pulls/{_PULL_REQUEST}/reviews?per_page=100&page=1"
    response = provider._request(
        "GET",
        review_url,
        timeout=30.0,
        headers=provider._headers(token.reveal()),
        body=None,
    )
    assert response.status == 200
    reviews = json.loads(response.body.decode("utf-8"))
    marker = f"revision={head}"
    matching = [
        review
        for review in reviews
        if isinstance(review, dict)
        and isinstance(review.get("body"), str)
        and "greenhouses:review ref=" in review["body"]
        and marker in review["body"]
    ]
    assert matching, "expected a review carrying the hidden marker and head"
    review = matching[-1]
    print(f"live review author: {review.get('user')}")
    print(f"live review body:\n{review.get('body')}")
    assert first.result in {"created", "existing"}
    writes_before = time.monotonic()
    second = provider.publish(
        Publication(
            key=revision_of({"second": head}),
            operation=publication.operation,
            item=publication.item,
            identity=publication.identity,
            artifact=publication.artifact,
            fence=publication.fence,
        ),
        timeout=30.0,
    )
    assert second.result == "existing"
    print(f"second live run result: {second.result} at {writes_before}")
