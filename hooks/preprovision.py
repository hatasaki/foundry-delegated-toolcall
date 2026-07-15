"""Validate prerequisites and normalize azd inputs before provisioning."""

from __future__ import annotations

import os
import re
import time
import urllib.parse

from common import (
    ARM_ROOT,
    AutomationError,
    arm_request,
    bool_env,
    cognitive_services_account_subscription_id,
    env,
    get_access_token,
    log,
    main_guard,
    normalize_openai_v1_endpoint,
    optional_env,
    parse_foundry_project_endpoint,
    require_command_version,
    resolve_project_resource_id,
    run,
    set_azd_env,
    set_default,
    validate_resource_name,
)


def _account_context() -> tuple[str, str]:
    subscription_id = env("AZURE_SUBSCRIPTION_ID")
    tenant_id = env("AZURE_TENANT_ID")
    return subscription_id, tenant_id


def _ensure_resource_provider(subscription_id: str, namespace: str) -> None:
    provider_url = (
        f"{ARM_ROOT}/subscriptions/{subscription_id}/providers/{namespace}"
        "?api-version=2021-04-01"
    )
    _, provider = arm_request("GET", provider_url, allowed_statuses=(200,))
    if provider.get("registrationState") == "Registered":
        return
    register_url = (
        f"{ARM_ROOT}/subscriptions/{subscription_id}/providers/{namespace}/register"
        "?api-version=2021-04-01"
    )
    arm_request("POST", register_url, body={}, allowed_statuses=(200, 202))
    for _ in range(30):
        _, provider = arm_request("GET", provider_url, allowed_statuses=(200,))
        if provider.get("registrationState") == "Registered":
            log(f"Registered Azure resource provider {namespace}")
            return
        time.sleep(2)
    raise AutomationError(f"Azure resource provider {namespace} did not register in time")


def action() -> None:
    require_command_version("azd", ["version"], (1, 17, 2))
    connection_help = run(["azd", "ai", "connection", "create", "--help"])
    toolbox_help = run(["azd", "ai", "toolbox", "create", "--help"])
    oauth_flags = ("oauth2", "--authorization-url", "--token-url", "--client-id", "--client-secret")
    if any(flag not in connection_help for flag in oauth_flags):
        raise AutomationError(
            "The installed Foundry azd extension does not support "
            "custom OAuth2 project connections"
        )
    if "--from-file" not in toolbox_help or "connections" not in toolbox_help:
        raise AutomationError(
            "The installed Foundry azd extension does not support connection-backed Toolboxes"
        )

    subscription_id, tenant_id = _account_context()
    _ensure_resource_provider(subscription_id, "Microsoft.App")
    location = set_default("AZURE_LOCATION", "japaneast")
    endpoint = env("FOUNDRY_PROJECT_ENDPOINT").rstrip("/")
    model = env("AZURE_AI_MODEL_DEPLOYMENT_NAME")
    parts = parse_foundry_project_endpoint(endpoint)

    defaults = {
        "MCP_API_APP_NAME": "mcp-func-api",
        "MCP_OAUTH_CLIENT_APP_NAME": "foundry-mcp-oauth-client",
        "MCP_SCOPE_NAME": "access_as_user",
        "MCP_CONNECTION_NAME": "mcpconn",
        "HOSTED_AGENT_NAME": "mcp-passthrough-agent",
        "OPENAI_V1_HOSTED_AGENT_NAME": "mcp-openai-v1-agent",
        "TOOLBOX_NAME": "agent-tools",
        "HOSTED_AGENT_RUNTIME": "python_3_13",
        "HOSTED_AGENT_RESPONSES_PROTOCOL_VERSION": "2.0.0",
        "DEPLOY_OPENAI_V1_HOSTED_AGENT": "false",
    }
    resolved = {name: set_default(name, value) for name, value in defaults.items()}

    for name in (
        "MCP_API_APP_NAME",
        "MCP_OAUTH_CLIENT_APP_NAME",
        "MCP_SCOPE_NAME",
        "HOSTED_AGENT_NAME",
        "OPENAI_V1_HOSTED_AGENT_NAME",
        "TOOLBOX_NAME",
    ):
        validate_resource_name(resolved[name], name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,32}", resolved["MCP_CONNECTION_NAME"]):
        raise AutomationError(
            "MCP_CONNECTION_NAME must be 3-33 characters and contain only "
            "letters, digits, underscores, or hyphens"
        )

    if bool_env("DEPLOY_OPENAI_V1_HOSTED_AGENT"):
        openai_v1_endpoint = normalize_openai_v1_endpoint(
            env("OPENAI_V1_MODEL_ENDPOINT")
        )
        model_deployment = env("OPENAI_V1_MODEL_DEPLOYMENT_NAME")
        validate_resource_name(
            model_deployment,
            "OPENAI_V1_MODEL_DEPLOYMENT_NAME",
        )
        model_account_id = env("OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID").rstrip("/")
        cognitive_services_account_subscription_id(model_account_id)
        model_account_url = f"{ARM_ROOT}{model_account_id}?api-version=2025-06-01"
        arm_request("GET", model_account_url, allowed_statuses=(200,))
        if openai_v1_endpoint != env("OPENAI_V1_MODEL_ENDPOINT"):
            set_azd_env("OPENAI_V1_MODEL_ENDPOINT", openai_v1_endpoint)
        log(
            "Validated cross-account OpenAI v1 model configuration: "
            f"host={urllib.parse.urlparse(openai_v1_endpoint).hostname}, "
            f"model={model_deployment}"
        )

    # Acquiring the data-plane token catches tenant/session issues before ARM deployment.
    get_access_token("https://ai.azure.com")
    project_resource_id = resolve_project_resource_id(endpoint, subscription_id)
    if not optional_env("FOUNDRY_PROJECT_RESOURCE_ID"):
        set_azd_env("FOUNDRY_PROJECT_RESOURCE_ID", project_resource_id)

    os.environ["FOUNDRY_PROJECT_ENDPOINT"] = endpoint
    log(
        "Validated Azure/Foundry context: "
        f"subscription={subscription_id}, tenant={tenant_id}, location={location}, "
        f"project={parts.account_name}/{parts.project_name}, model={model}"
    )


if __name__ == "__main__":
    main_guard(action)
