from __future__ import annotations

import hashlib
import zipfile
from io import BytesIO
from pathlib import Path

import postdeploy
from postdeploy import (
    _deterministic_agent_zip,
    _ensure_cognitive_services_user_role_assignment,
    _extract_instance_principal_id,
    _extract_version,
    _toolbox_version_matches,
)


def test_agent_zip_is_flat_and_deterministic(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("example==1\n", encoding="utf-8")

    first = _deterministic_agent_zip(tmp_path)
    second = _deterministic_agent_zip(tmp_path)

    assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
    with zipfile.ZipFile(BytesIO(first)) as archive:
        assert archive.namelist() == ["main.py", "requirements.txt"]


def test_extract_agent_version_from_envelope() -> None:
    assert _extract_version({"versions": {"latest": {"version": "7"}}}) == "7"
    assert _extract_version({"version": "8"}) == "8"


def test_extract_agent_instance_principal_from_envelope() -> None:
    payload = {
        "versions": {
            "latest": {
                "instance_identity": {"principal_id": "agent-principal-id"}
            }
        }
    }
    assert _extract_instance_principal_id(payload) == "agent-principal-id"


def test_cognitive_services_user_role_assignment_targets_model_account(monkeypatch) -> None:
    requests = []

    def fake_arm_request(method, url, *, body=None, allowed_statuses=()):
        requests.append({"method": method, "url": url, "body": body})
        return 201, {}

    monkeypatch.setattr(postdeploy, "arm_request", fake_arm_request)
    account_id = (
        "/subscriptions/target-subscription/resourceGroups/model-rg/providers/"
        "Microsoft.CognitiveServices/accounts/model-account"
    )

    _ensure_cognitive_services_user_role_assignment(account_id, "agent-principal-id")

    request = requests[0]
    assert request["method"] == "PUT"
    assert request["url"].startswith(
        f"https://management.azure.com{account_id}/providers/"
        "Microsoft.Authorization/roleAssignments/"
    )
    assert request["body"]["properties"]["principalId"] == "agent-principal-id"
    assert request["body"]["properties"]["roleDefinitionId"].endswith(
        "/a97b65f3-24c7-4388-baec-2e87135dc908"
    )


def test_toolbox_definition_match_accepts_full_connection_id() -> None:
    connection_id = (
        "/subscriptions/s/resourceGroups/r/providers/x/accounts/a/projects/p/"
        "connections/mcpconn"
    )
    toolbox = {
        "tools": [
            {
                "type": "mcp",
                "server_label": "funcmcp",
                "server_url": "https://func.azurewebsites.net/runtime/webhooks/mcp",
                "project_connection_id": connection_id,
                "require_approval": "never",
            }
        ]
    }
    assert _toolbox_version_matches(
        toolbox,
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "mcpconn",
        connection_id,
    )


def test_toolbox_connection_attachment_match() -> None:
    assert _toolbox_version_matches(
        {"connections": [{"name": "mcpconn"}]},
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "mcpconn",
        "/projects/p/connections/mcpconn",
    )
