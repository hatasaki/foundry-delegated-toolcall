"""Claim validation for authenticated Azure Functions MCP tool triggers.

App Service Easy Auth rejects every unauthenticated MCP request before the
Functions MCP extension handles it. Tool triggers additionally validate the
verified X-MS-CLIENT-PRINCIPAL passed through MCPToolContext.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ClientPrincipal:
    """Normalized Easy Auth client principal."""

    identity_provider: str
    user_id: str | None
    user_name: str | None
    tenant_id: str | None
    claims: Mapping[str, tuple[str, ...]]

    def first_claim(self, *claim_types: str) -> str | None:
        for claim_type in claim_types:
            values = self.claims.get(claim_type)
            if values:
                return values[0]
        return None


class PrincipalDecodeError(ValueError):
    """Raised when an Easy Auth principal header is present but malformed."""


class PrincipalAuthorizationError(PermissionError):
    """Raised when an authenticated principal lacks required claims."""


def _decode_base64(value: str) -> bytes:
    padded = value + ("=" * (-len(value) % 4))
    try:
        return base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PrincipalDecodeError("X-MS-CLIENT-PRINCIPAL is not valid Base64") from exc


def decode_client_principal(value: str) -> ClientPrincipal:
    """Decode and normalize an X-MS-CLIENT-PRINCIPAL header value."""

    try:
        payload = json.loads(_decode_base64(value).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrincipalDecodeError("X-MS-CLIENT-PRINCIPAL is not valid UTF-8 JSON") from exc

    if not isinstance(payload, dict):
        raise PrincipalDecodeError("X-MS-CLIENT-PRINCIPAL must contain a JSON object")

    normalized_claims: dict[str, list[str]] = {}
    raw_claims = payload.get("claims", [])
    if not isinstance(raw_claims, list):
        raise PrincipalDecodeError("The principal claims member must be an array")

    for claim in raw_claims:
        if not isinstance(claim, dict):
            continue
        claim_type = claim.get("typ")
        claim_value = claim.get("val")
        if isinstance(claim_type, str) and isinstance(claim_value, str):
            normalized_claims.setdefault(claim_type, []).append(claim_value)

    claims = {key: tuple(values) for key, values in normalized_claims.items()}

    def first(*names: str) -> str | None:
        for name in names:
            values = claims.get(name)
            if values:
                return values[0]
        return None

    return ClientPrincipal(
        identity_provider=str(payload.get("auth_typ") or "aad"),
        user_id=first(
            "oid",
            "http://schemas.microsoft.com/identity/claims/objectidentifier",
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier",
            "sub",
        ),
        user_name=first(
            "preferred_username",
            "upn",
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn",
            "name",
        ),
        tenant_id=first(
            "tid",
            "http://schemas.microsoft.com/identity/claims/tenantid",
        ),
        claims=claims,
    )


def principal_from_headers(headers: Mapping[str, str]) -> ClientPrincipal | None:
    """Return the verified principal injected by Easy Auth, if present."""

    value = next(
        (
            header_value
            for key, header_value in headers.items()
            if key.lower() == "x-ms-client-principal"
        ),
        None,
    )
    if not value:
        return None
    return decode_client_principal(value)


def _delegated_scopes(principal: ClientPrincipal) -> set[str]:
    values: list[str] = []
    for claim_type in (
        "scp",
        "scope",
        "http://schemas.microsoft.com/identity/claims/scope",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/scope",
    ):
        values.extend(principal.claims.get(claim_type, ()))
    return {scope for value in values for scope in value.split() if scope}


def validate_client_principal(
    principal: ClientPrincipal,
    *,
    allowed_tenant_id: str,
    allowed_scopes: set[str],
) -> ClientPrincipal:
    """Validate tenant, delegated scope, and stable user identity claims."""

    if not allowed_tenant_id:
        raise PrincipalAuthorizationError("allowed tenant is not configured")
    if not allowed_scopes:
        raise PrincipalAuthorizationError("allowed delegated scope is not configured")
    if not principal.tenant_id or principal.tenant_id.lower() != allowed_tenant_id.lower():
        raise PrincipalAuthorizationError("tenant not allowed")
    if not (_delegated_scopes(principal) & allowed_scopes):
        raise PrincipalAuthorizationError("required delegated scope missing")
    if not principal.user_id:
        raise PrincipalAuthorizationError("user object identifier missing")
    return principal


def _authorization_settings() -> tuple[str, set[str]]:
    tenant_id = (os.getenv("MCP_ALLOWED_TENANT_ID") or os.getenv("AZURE_TENANT_ID") or "").strip()
    raw_scopes = (
        os.getenv("MCP_ALLOWED_SCOPES")
        or os.getenv("MCP_SCOPE_NAME")
        or "access_as_user"
    )
    scopes = {scope for value in raw_scopes.split(",") for scope in value.split() if scope}
    return tenant_id, scopes


def _headers_from_mcp_context(context: Mapping[str, Any]) -> Mapping[str, str]:
    """Extract HTTP transport headers from an MCP tool invocation context."""

    transport = context.get("transport")
    if not isinstance(transport, Mapping):
        raise PrincipalAuthorizationError("MCP transport context is missing")
    properties = transport.get("properties")
    if not isinstance(properties, Mapping):
        raise PrincipalAuthorizationError("MCP transport properties are missing")
    headers = properties.get("headers")
    if not isinstance(headers, Mapping):
        raise PrincipalAuthorizationError("MCP transport headers are missing")
    return {
        str(name): str(value)
        for name, value in headers.items()
        if isinstance(name, str) and isinstance(value, str)
    }


def require_principal_from_mcp_context(context: Mapping[str, Any]) -> ClientPrincipal:
    """Return a fully validated Easy Auth principal from an MCP tool call."""

    principal = principal_from_headers(_headers_from_mcp_context(context))
    if principal is None:
        raise PrincipalAuthorizationError("authenticated principal is missing")
    tenant_id, allowed_scopes = _authorization_settings()
    return validate_client_principal(
        principal,
        allowed_tenant_id=tenant_id,
        allowed_scopes=allowed_scopes,
    )
