from __future__ import annotations

import asyncio
import base64
import json

from function_app import app

FUNCTIONS = app.get_functions()


def _principal_header() -> str:
    payload = {
        "auth_typ": "aad",
        "claims": [
            {"typ": "oid", "val": "user-object-id"},
            {"typ": "preferred_username", "val": "user@example.com"},
            {"typ": "tid", "val": "tenant-id"},
            {"typ": "scp", "val": "access_as_user"},
        ],
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


def _trigger_bindings() -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for function in FUNCTIONS:
        raw_bindings = [json.loads(binding) for binding in function.get_raw_bindings()]
        trigger = next(binding for binding in raw_bindings if binding["type"] == "mcpToolTrigger")
        result[function.get_function_name()] = trigger
    return result


def test_function_app_exposes_only_mcp_tool_triggers() -> None:
    bindings = _trigger_bindings()
    assert set(bindings) == {"who_am_i", "echo_as_user"}
    assert all(binding["type"] == "mcpToolTrigger" for binding in bindings.values())
    assert bindings["who_am_i"]["description"]

    echo_properties = json.loads(str(bindings["echo_as_user"]["toolProperties"]))
    assert echo_properties == [
        {
            "propertyName": "message",
            "propertyType": "string",
            "description": "Text to echo with the verified delegated user's identity.",
            "isArray": False,
            "isRequired": True,
        }
    ]


def test_who_am_i_trigger_uses_transport_principal() -> None:
    function = next(
        function
        for function in FUNCTIONS
        if function.get_function_name() == "who_am_i"
    )
    invocation = {
        "arguments": {},
        "transport": {
            "properties": {
                "headers": {"X-MS-CLIENT-PRINCIPAL": _principal_header()}
            }
        },
    }

    output = asyncio.run(function.get_user_function()(json.dumps(invocation)))
    assert json.loads(output) == {
        "identity_provider": "aad",
        "user_id": "user-object-id",
        "user_name": "user@example.com",
        "tenant_id": "tenant-id",
    }
