"""Pure result builders used by Azure Functions MCP tool triggers."""

from __future__ import annotations

from typing import Any

from auth import ClientPrincipal


def principal_result(principal: ClientPrincipal) -> dict[str, Any]:
    return {
        "identity_provider": principal.identity_provider,
        "user_id": principal.user_id,
        "user_name": principal.user_name,
        "tenant_id": principal.tenant_id,
    }


def echo_result(message: str, principal: ClientPrincipal) -> dict[str, Any]:
    """Build a bounded echo response for the delegated caller."""

    if len(message) > 4000:
        raise ValueError("message must contain at most 4000 characters")
    return {
        "message": message,
        "caller": principal_result(principal),
    }
