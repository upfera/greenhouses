"""Contract checks against the pinned OpenHands 1.73.1 OpenAPI document."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from openhands_support import (
    CONVERSATION_ID,
    OPENAPI,
    OPENHANDS_KEY,
    PROFILE_ID,
    all_fixtures,
    fixture,
)

from greenhouses.adapters.openhands import (
    _STATUSES,
    DEFAULT_WORKSPACE_DIR,
    OPENHANDS_API_VERSION,
    OPENHANDS_SESSION_HEADER,
    _initial_message,
    _payload,
)
from greenhouses.core import ExecutionRequest
from greenhouses.roles.triage import instructions


def _openapi() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(OPENAPI.read_text(encoding="utf-8"))
    return document


def _schema(document: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    schemas = document["components"]["schemas"]
    schema: Mapping[str, Any] = schemas[name]
    return schema


def _start_payload() -> Mapping[str, object]:
    request = ExecutionRequest(
        snapshot={"title": "Triage me", "ref": "7", "revision": "rev-7"},
        instructions=instructions(),
        environment={},
        arguments=(),
    )
    return _payload(_initial_message(request), PROFILE_ID)


def test_pinned_openapi_matches_the_documented_adapter_version() -> None:
    document = _openapi()
    assert document["info"]["version"] == OPENHANDS_API_VERSION == "1.73.1"


def test_adapter_routes_exist_in_the_pinned_openapi() -> None:
    paths = _openapi()["paths"]
    assert "post" in paths["/api/conversations"]
    assert "get" in paths["/api/conversations/{conversation_id}"]
    assert "get" in paths["/api/conversations/{conversation_id}/agent_final_response"]
    assert "post" in paths["/api/conversations/{conversation_id}/interrupt"]
    assert "get" in paths["/api/agent-profiles"]
    assert "/api/conversations/{conversation_id}/stop" not in paths
    assert not any(path.startswith("/api/v1/") for path in paths)


def test_session_api_key_header_matches_the_openapi_security_scheme() -> None:
    schemes = _openapi()["components"]["securitySchemes"]
    assert schemes["APIKeyHeader"]["in"] == "header"
    assert schemes["APIKeyHeader"]["name"] == OPENHANDS_SESSION_HEADER == "X-Session-API-Key"


def test_start_payload_conforms_to_start_conversation_request() -> None:
    document = _openapi()
    start = _schema(document, "StartConversationRequest")
    properties = start["properties"]
    payload = _start_payload()
    assert set(payload) <= set(properties)
    assert {"workspace", "agent_profile_id", "initial_message"} <= set(payload)
    assert "initial_user_msg" not in properties

    workspace_schema = _schema(document, "LocalWorkspace-Input")
    workspace = payload["workspace"]
    assert isinstance(workspace, Mapping)
    assert set(workspace_schema["required"]) <= set(workspace)
    assert workspace["working_dir"] == DEFAULT_WORKSPACE_DIR
    assert DEFAULT_WORKSPACE_DIR.startswith("/")
    assert isinstance(payload["agent_profile_id"], str)

    send = _schema(document, "SendMessageRequest")
    initial = payload["initial_message"]
    assert isinstance(initial, Mapping)
    assert set(initial) <= set(send["properties"])
    content = initial["content"]
    assert isinstance(content, list) and content
    text_content = _schema(document, "TextContent")
    for block in content:
        assert isinstance(block, Mapping)
        assert set(text_content["required"]) <= set(block)
        assert block["type"] == "text"


def test_conversation_status_and_final_response_shapes_match_the_adapter() -> None:
    document = _openapi()
    info = _schema(document, "ConversationInfo")
    assert "execution_status" in info["properties"]
    assert "status" not in info["properties"]
    status = _schema(document, "ConversationExecutionStatus")
    assert set(_STATUSES) == set(status["enum"])
    final = _schema(document, "AgentResponseResult")
    assert final["required"] == ["response"]
    assert final["properties"]["response"]["type"] == "string"


def test_recorded_fixtures_follow_the_pinned_protocol() -> None:
    for path in all_fixtures():
        entry = fixture(path.name)
        request = entry["request"]
        assert not request["path"].startswith("/api/v1/")
        assert request["headers"].get("x-session-api-key") == "***"
        assert "authorization" not in request["headers"]
        assert OPENHANDS_KEY not in json.dumps(entry)
    start = fixture("start.json")
    assert start["response"]["status"] == 201
    assert start["request"]["body"]["workspace"] == {"working_dir": DEFAULT_WORKSPACE_DIR}
    assert start["response"]["body"]["workspace"]["working_dir"] == DEFAULT_WORKSPACE_DIR
    assert fixture("poll_running.json")["response"]["body"]["execution_status"] == "running"
    assert fixture("poll_succeeded.json")["response"]["body"]["execution_status"] == "finished"
    assert fixture("poll_failed.json")["response"]["body"]["execution_status"] == "error"
    assert fixture("poll_stopped.json")["response"]["body"]["execution_status"] == "paused"
    assert fixture("result.json")["request"]["path"] == (
        f"/api/conversations/{CONVERSATION_ID}/agent_final_response"
    )
    assert fixture("stop.json")["response"]["body"] == {"success": True}
