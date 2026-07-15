from __future__ import annotations

from typing import Any

import postprovision
from postprovision import _configure_easy_auth, _connection_matches


def test_custom_oauth_connection_matches() -> None:
    connection = {
        "properties": {
            "authType": "OAuth2",
            "category": "RemoteTool",
            "target": "https://func.azurewebsites.net/runtime/webhooks/mcp",
            "Scopes": [
                "api://00000000-0000-0000-0000-000000000001/access_as_user",
                "offline_access",
                "openid",
            ],
            "Credentials": {
                "ClientId": "00000000-0000-0000-0000-000000000002",
            },
        }
    }
    assert _connection_matches(
        connection,
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "00000000-0000-0000-0000-000000000002",
        "api://00000000-0000-0000-0000-000000000001/access_as_user",
    )


def test_user_entra_connection_is_rejected() -> None:
    connection = {
        "properties": {
            "authType": "UserEntraToken",
            "category": "RemoteTool",
            "target": "https://func.azurewebsites.net/runtime/webhooks/mcp",
            "audience": "api://wrong",
        }
    }
    assert not _connection_matches(
        connection,
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "00000000-0000-0000-0000-000000000002",
        "api://00000000-0000-0000-0000-000000000001/access_as_user",
    )


def test_easy_auth_requires_identity_for_every_mcp_request(monkeypatch) -> None:
    requests: list[dict[str, Any]] = []
    settings: dict[str, str] = {}

    def fake_arm_request(method, url, *, body=None, allowed_statuses=()):
        requests.append({"method": method, "url": url, "body": body})
        return 200, {}

    def fake_update_function_settings(_site_root, updates):
        settings.update(updates)

    monkeypatch.setattr(postprovision, "arm_request", fake_arm_request)
    monkeypatch.setattr(
        postprovision,
        "_update_function_settings",
        fake_update_function_settings,
    )

    _configure_easy_auth(
        "subscription-id",
        "resource-group",
        "function-name",
        "tenant-id",
        "api-app-id",
        "oauth-client-app-id",
        "access_as_user",
    )

    properties = requests[0]["body"]["properties"]
    assert properties["globalValidation"] == {
        "requireAuthentication": True,
        "unauthenticatedClientAction": "Return401",
    }
    validation = properties["identityProviders"]["azureActiveDirectory"]["validation"]
    assert validation["jwtClaimChecks"]["allowedClientApplications"] == [
        "oauth-client-app-id"
    ]
    assert settings["WEBSITE_AUTH_PRM_DEFAULT_WITH_SCOPES"] == (
        "api://api-app-id/access_as_user"
    )
    assert "MCP_ALLOW_ANONYMOUS_DISCOVERY" not in settings
