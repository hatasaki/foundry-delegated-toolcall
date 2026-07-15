from __future__ import annotations

import base64
import json

import pytest
from auth import (
    PrincipalAuthorizationError,
    PrincipalDecodeError,
    decode_client_principal,
    require_principal_from_mcp_context,
)


def _principal_header(
    *,
    tenant_id: str = "tenant-id",
    scopes: str = "access_as_user",
    user_id: str | None = "user-object-id",
) -> str:
    claims = [
        {"typ": "preferred_username", "val": "user@example.com"},
        {"typ": "tid", "val": tenant_id},
        {"typ": "scp", "val": scopes},
    ]
    if user_id is not None:
        claims.append({"typ": "oid", "val": user_id})
    payload = {
        "auth_typ": "aad",
        "claims": claims,
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


def _mcp_context(principal: str | None = None) -> dict[str, object]:
    headers = {"Content-Type": "application/json"}
    if principal is not None:
        headers["X-MS-CLIENT-PRINCIPAL"] = principal
    return {
        "arguments": {},
        "transport": {
            "properties": {
                "headers": headers,
            }
        },
    }


def test_decode_easy_auth_principal() -> None:
    principal = decode_client_principal(_principal_header())
    assert principal.user_id == "user-object-id"
    assert principal.user_name == "user@example.com"
    assert principal.tenant_id == "tenant-id"


def test_malformed_principal_fails_closed() -> None:
    with pytest.raises(PrincipalDecodeError):
        decode_client_principal("not-base64")


def test_mcp_context_requires_verified_principal() -> None:
    with pytest.raises(
        PrincipalAuthorizationError,
        match="authenticated principal is missing",
    ):
        require_principal_from_mcp_context(_mcp_context())


def test_mcp_context_propagates_verified_principal() -> None:
    principal = require_principal_from_mcp_context(_mcp_context(_principal_header()))
    assert principal.user_id == "user-object-id"
    assert principal.user_name == "user@example.com"


def test_mcp_context_accepts_case_insensitive_principal_header() -> None:
    context = _mcp_context()
    headers = context["transport"]["properties"]["headers"]  # type: ignore[index]
    headers["x-ms-client-principal"] = _principal_header()
    assert require_principal_from_mcp_context(context).tenant_id == "tenant-id"


def test_mcp_context_requires_transport_headers() -> None:
    with pytest.raises(PrincipalAuthorizationError, match="transport context is missing"):
        require_principal_from_mcp_context({})


@pytest.mark.parametrize(
    "principal,expected_message",
    [
        (_principal_header(tenant_id="other-tenant"), "tenant not allowed"),
        (_principal_header(scopes="other.scope"), "required delegated scope missing"),
        (_principal_header(user_id=None), "user object identifier missing"),
    ],
)
def test_invalid_claims_are_forbidden(principal: str, expected_message: str) -> None:
    with pytest.raises(PrincipalAuthorizationError, match=expected_message):
        require_principal_from_mcp_context(_mcp_context(principal))
