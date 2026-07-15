# Repository instructions

- This repository implements a stateless streamable HTTP MCP server on Azure Functions and two Microsoft Foundry Hosted Agent variants.
- Implement MCP tools with Azure Functions Python v2 MCP tool triggers at `/runtime/webhooks/mcp`; do not reintroduce the SDK custom handler.
- The connection authentication type is custom `OAuth2` identity passthrough. Preserve the separate MCP API app and OAuth client app.
- Keep Easy Auth at `Return401`; every MCP protocol request, including `initialize` and `tools/list`, requires authentication.
- Keep the Functions MCP system webhook authorization level at `Anonymous` so Entra OAuth is the only transport authentication layer.
- Validate `tid`, delegated `scp`, and `oid` from the verified `X-MS-CLIENT-PRINCIPAL` again inside every MCP tool trigger.
- Never accept or log raw user bearer tokens in application code. Foundry stores and refreshes per-user OAuth credentials.
- Never persist the OAuth client secret in source files, azd environment values, logs, or Hosted Agent environment variables.
- Keep the optional OpenAI v1 Hosted Agent on `OpenAIChatClient(base_url=..., credential=...)`; its model must come directly from `OPENAI_V1_MODEL_ENDPOINT`, never from `FOUNDRY_PROJECT_ENDPOINT`.
- Use the Hosted Agent managed identity with `https://ai.azure.com/.default` and `Cognitive Services User` on the target model account; never add a model API key.
- Keep the MCP server compatible with Azure Functions MCP bindings: https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp
- Follow the MCP specification: https://modelcontextprotocol.io/specification/
- Follow Microsoft Foundry MCP authentication guidance: https://learn.microsoft.com/azure/foundry/agents/how-to/mcp-authentication
- Follow Azure Functions MCP trigger guidance: https://learn.microsoft.com/azure/azure-functions/functions-bindings-mcp-tool-trigger
- Treat Hosted Agents, Toolbox, source-code deployment, and related APIs as preview surfaces. Keep API versions centralized in `hooks/common.py`.
