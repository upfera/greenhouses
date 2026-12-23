"""The implement role's request and artifact validation."""

from __future__ import annotations

import pytest
from implement_support import patch_for

from greenhouses.core import (
    ArtifactError,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    revision_of,
)
from greenhouses.roles.implement import ImplementRole, instructions


def _item() -> WorkItem:
    content = {"title": "Issue", "state": "open", "labels": "", "body": "Do it."}
    return WorkItem(WorkItemRef("7"), revision_of(content), content)


def _artifact(content: dict[str, str]) -> ResultArtifact:
    return ResultArtifact(version="1", summary="implement", content=content)


def _content(item: WorkItem, **overrides: str) -> dict[str, str]:
    content = {
        "ref": item.reference.id,
        "revision": item.revision,
        "title": "feat: add the thing",
        "body": "What was done:\n- Added it.\n",
        "patch": patch_for("a.txt", "a\n"),
    }
    content.update(overrides)
    return content


def test_role_identity_and_request_without_and_with_workspace() -> None:
    role = ImplementRole()
    assert role.role() == "implement"
    assert role.requested_grants() == frozenset()
    item = _item()
    request = role.build_request(item)
    assert request.snapshot == {**item.content, "ref": "7", "revision": item.revision}
    assert request.instructions == instructions()
    assert '"version":"1"' in request.instructions
    assert "final message must be exactly one JSON object" in request.instructions
    assert "workspace" in request.instructions
    assert request.environment == {}
    assert request.arguments == ()

    seen: list[WorkItemRef] = []

    def workspace(reference: WorkItemRef) -> str:
        seen.append(reference)
        return "/workspace/clone"

    with_workspace = ImplementRole(workspace=workspace).build_request(item)
    assert seen == [WorkItemRef("7")]
    assert with_workspace.snapshot["workspace"] == "/workspace/clone"


def test_role_validates_a_matching_artifact() -> None:
    item = _item()
    ImplementRole().validate(item, _artifact(_content(item)))


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"extra": "x"}, "unknown key"),
        ({"title": "not conventional"}, "Conventional Commit"),
        ({"body": "   "}, "empty body"),
        ({"patch": "diff --git a/a b/a\n"}, "format-patch"),
        ({"patch": patch_for(".github/workflows/ci.yml", "x\n")}, ".github"),
        ({"patch": patch_for(".github", "x\n")}, ".github"),
    ],
)
def test_role_rejects_artifact_defects(overrides: dict[str, str], needle: str) -> None:
    item = _item()
    content = _content(item)
    content.update(overrides)
    with pytest.raises(ArtifactError, match=needle):
        ImplementRole().validate(item, _artifact(content))


def test_role_rejects_missing_envelope_and_wrong_work_item() -> None:
    item = _item()
    role = ImplementRole()
    with pytest.raises(ArtifactError, match="misses the key"):
        role.validate(item, _artifact({"ref": "7", "revision": item.revision}))
    with pytest.raises(ArtifactError, match="different work item"):
        role.validate(item, _artifact(_content(item, ref="8")))
    with pytest.raises(ArtifactError, match="different revision"):
        role.validate(item, _artifact(_content(item, revision="wrong")))
