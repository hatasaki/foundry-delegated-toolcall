"""Authenticated MCP tools implemented with Azure Functions MCP triggers."""

import json

import azure.functions as func
from auth import require_principal_from_mcp_context
from azure.functions.mcp import MCPToolContext
from tools import echo_result, principal_result

app = func.FunctionApp()


@app.mcp_tool()
def who_am_i(context: MCPToolContext) -> str:
    """Return the verified Microsoft Entra identity delegated to this tool call."""

    principal = require_principal_from_mcp_context(context)
    return json.dumps(principal_result(principal), separators=(",", ":"))


@app.mcp_tool()
@app.mcp_tool_property(
    arg_name="message",
    description="Text to echo with the verified delegated user's identity.",
    is_required=True,
)
def echo_as_user(context: MCPToolContext, message: str) -> str:
    """Echo text together with the verified delegated Microsoft Entra identity."""

    principal = require_principal_from_mcp_context(context)
    return json.dumps(echo_result(message, principal), separators=(",", ":"))
