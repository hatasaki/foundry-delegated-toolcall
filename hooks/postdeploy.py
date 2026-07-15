"""Publish the toolbox and deploy the Hosted Agent from a deterministic source zip."""

from __future__ import annotations

import hashlib
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

from common import (
    ARM_ROOT,
    FOUNDRY_API_VERSION,
    HOSTED_AGENT_API_VERSION,
    HOSTED_AGENT_FEATURES,
    ROOT,
    AutomationError,
    HttpResponseError,
    arm_request,
    bool_env,
    cognitive_services_account_subscription_id,
    env,
    foundry_request,
    get_access_token,
    log,
    main_guard,
    normalize_openai_v1_endpoint,
    optional_env,
    project_data_url,
    quote_segment,
    request_multipart_json,
    run,
    run_json,
    set_azd_env,
    unset_azd_env,
    warn,
)

_COGNITIVE_SERVICES_USER_ROLE_ID = "a97b65f3-24c7-4388-baec-2e87135dc908"


def _wait_for_function() -> None:
    subscription_id = env("AZURE_SUBSCRIPTION_ID")
    resource_group = env("AZURE_RESOURCE_GROUP")
    function_name = env("AZURE_FUNCTION_NAME")
    mcp_url = env("MCP_FUNCTION_URL")
    functions_url = (
        f"{ARM_ROOT}/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.Web/sites/{function_name}/functions"
        "?api-version=2024-04-01"
    )
    expected_functions = {"who_am_i", "echo_as_user"}
    last_error = ""
    for attempt in range(36):
        try:
            status, payload = arm_request(
                "GET",
                functions_url,
                allowed_statuses=(200, 404),
            )
            values = payload.get("value", []) if status == 200 and isinstance(payload, dict) else []
            indexed = {
                str(item.get("name", "")).rsplit("/", 1)[-1]
                for item in values
                if isinstance(item, dict)
            }
            missing = expected_functions - indexed
            if missing:
                last_error = f"MCP trigger functions not indexed: {sorted(missing)}"
                raise RuntimeError(last_error)

            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "deployment-probe", "version": "1.0"},
                    },
                },
                separators=(",", ":"),
            ).encode("utf-8")
            request = urllib.request.Request(
                mcp_url,
                data=body,
                method="POST",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    "User-Agent": "foundry-mcp-auth-probe/1.0",
                },
            )
            with urllib.request.urlopen(request, timeout=20) as response:
                last_error = f"unexpected anonymous HTTP {response.status}"
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                log("Azure Functions MCP triggers are indexed and Easy Auth requires identity")
                return
            last_error = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, RuntimeError) as exc:
            last_error = str(exc)
        if attempt < 35:
            time.sleep(5)
    raise AutomationError(f"Authenticated MCP trigger readiness check failed: {last_error}")


def _connection_matches(actual: str, expected_name: str, expected_id: str) -> bool:
    return actual == expected_name or actual.rstrip("/").lower() == expected_id.rstrip("/").lower()


def _toolbox_version_matches(
    toolbox_version: dict[str, Any],
    function_url: str,
    connection_name: str,
    connection_id: str,
) -> bool:
    connections = toolbox_version.get("connections", [])
    for connection in connections if isinstance(connections, list) else []:
        if isinstance(connection, dict) and _connection_matches(
            str(connection.get("name", "")), connection_name, connection_id
        ):
            return True

    tools = toolbox_version.get("tools", [])
    for tool in tools if isinstance(tools, list) else []:
        if not isinstance(tool, dict) or tool.get("type") != "mcp":
            continue
        return all(
            (
                str(tool.get("server_url", "")).rstrip("/") == function_url.rstrip("/"),
                _connection_matches(
                    str(tool.get("project_connection_id", "")), connection_name, connection_id
                ),
            )
        )
    return False


def _ensure_toolbox() -> tuple[str, str]:
    endpoint = env("FOUNDRY_PROJECT_ENDPOINT")
    toolbox_name = env("TOOLBOX_NAME")
    function_url = env("MCP_FUNCTION_URL")
    connection_name = env("MCP_CONNECTION_NAME")
    connection_id = env("MCP_PROJECT_CONNECTION_ID")
    toolbox_url = project_data_url(
        endpoint, f"toolboxes/{quote_segment(toolbox_name)}?api-version={FOUNDRY_API_VERSION}"
    )

    status, toolbox = foundry_request("GET", toolbox_url, allowed_statuses=(200, 404))
    version = ""
    if status == 200 and isinstance(toolbox, dict):
        version = str(toolbox.get("default_version") or "")
        if version:
            version_url = project_data_url(
                endpoint,
                f"toolboxes/{quote_segment(toolbox_name)}/versions/{quote_segment(version)}"
                f"?api-version={FOUNDRY_API_VERSION}",
            )
            _, current = foundry_request("GET", version_url, allowed_statuses=(200,))
            if isinstance(current, dict) and _toolbox_version_matches(
                current, function_url, connection_name, connection_id
            ):
                log(f"Reusing Toolbox '{toolbox_name}' version {version}")
                endpoint_url = project_data_url(
                    endpoint,
                    f"toolboxes/{quote_segment(toolbox_name)}/versions/{quote_segment(version)}/mcp"
                    f"?api-version={FOUNDRY_API_VERSION}",
                )
                return version, endpoint_url

    # Current unified microsoft.foundry CLI materializes MCP tool metadata from
    # the attached RemoteTool connection. Recreate when the default version is
    # stale because the generic REST create endpoint doesn't materialize a
    # connection attachment into a tool entry.
    if status != 404:
        run(
            [
                "azd",
                "ai",
                "toolbox",
                "delete",
                toolbox_name,
                "--project-endpoint",
                endpoint,
                "--force",
                "--no-prompt",
            ]
        )
        status = 404

    if status == 404:
        toolbox_file = ROOT / "toolbox" / "toolbox.yaml"
        rendered_file = ROOT / ".azure" / "toolbox.oauth.generated.yaml"
        rendered_file.parent.mkdir(parents=True, exist_ok=True)
        rendered_file.write_text(
            "description: Custom OAuth passthrough tools hosted on Azure Functions\n"
            "connections:\n"
            f"  - name: {connection_name}\n",
            encoding="utf-8",
        )
        try:
            created_by_cli = run_json(
                [
                    "azd",
                    "ai",
                    "toolbox",
                    "create",
                    toolbox_name,
                    "--from-file",
                    str(rendered_file),
                    "--project-endpoint",
                    endpoint,
                    "--no-prompt",
                    "--output",
                    "json",
                ]
            )
        finally:
            rendered_file.unlink(missing_ok=True)
        if not isinstance(created_by_cli, dict):
            raise AutomationError(
                f"Foundry CLI did not return Toolbox details for {toolbox_file}"
            )
        version = str(
            created_by_cli.get("version")
            or created_by_cli.get("default_version")
            or "1"
        )
        endpoint_url = str(
            created_by_cli.get("mcp_endpoint")
            or project_data_url(
                endpoint,
                f"toolboxes/{quote_segment(toolbox_name)}/versions/{quote_segment(version)}/mcp"
                f"?api-version={FOUNDRY_API_VERSION}",
            )
        )
        log(f"Published Toolbox '{toolbox_name}' version {version}")
        return version, endpoint_url

    raise AutomationError(f"Unable to create Toolbox '{toolbox_name}'")


def _deterministic_agent_zip(source_dir: Path) -> bytes:
    files = ("main.py", "requirements.txt")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative_name in files:
            path = source_dir / relative_name
            if not path.is_file():
                raise AutomationError(f"Hosted Agent source file is missing: {path}")
            info = zipfile.ZipInfo(relative_name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    return output.getvalue()


def _multipart(metadata: dict[str, Any], code: bytes, agent_name: str) -> tuple[str, bytes]:
    boundary = f"----foundry-agent-{uuid.uuid4().hex}"
    buffer = io.BytesIO()

    def write(value: str | bytes) -> None:
        buffer.write(value.encode("utf-8") if isinstance(value, str) else value)

    write(f"--{boundary}\r\n")
    write('Content-Disposition: form-data; name="metadata"; filename="metadata.json"\r\n')
    write("Content-Type: application/json\r\n\r\n")
    write(json.dumps(metadata, separators=(",", ":")))
    write("\r\n")
    write(f"--{boundary}\r\n")
    write(f'Content-Disposition: form-data; name="code"; filename="{agent_name}.zip"\r\n')
    write("Content-Type: application/zip\r\n\r\n")
    write(code)
    write("\r\n")
    write(f"--{boundary}--\r\n")
    return f"multipart/form-data; boundary={boundary}", buffer.getvalue()


def _extract_version(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    direct = payload.get("version")
    if direct is not None and not isinstance(direct, (dict, list)):
        return str(direct)
    versions = payload.get("versions")
    if isinstance(versions, dict):
        latest = versions.get("latest")
        if isinstance(latest, dict) and latest.get("version") is not None:
            return str(latest["version"])
        if latest is not None and not isinstance(latest, (dict, list)):
            return str(latest)
    for value in payload.values():
        version = _extract_version(value)
        if version:
            return version
    return ""


def _extract_instance_principal_id(payload: Any) -> str:
    """Return the runtime identity principal ID from an agent response."""

    if not isinstance(payload, dict):
        return ""
    identity = payload.get("instance_identity")
    if isinstance(identity, dict):
        principal_id = identity.get("principal_id") or identity.get("principalId")
        if isinstance(principal_id, str) and principal_id:
            return principal_id
    for value in payload.values():
        principal_id = _extract_instance_principal_id(value)
        if principal_id:
            return principal_id
    return ""


def _ensure_cognitive_services_user_role_assignment(
    model_account_resource_id: str,
    principal_id: str,
) -> None:
    """Grant the Hosted Agent identity inference access on the target account."""

    scope = model_account_resource_id.rstrip("/")
    subscription_id = cognitive_services_account_subscription_id(scope)
    role_definition_id = (
        f"/subscriptions/{subscription_id}/providers/Microsoft.Authorization/"
        f"roleDefinitions/{_COGNITIVE_SERVICES_USER_ROLE_ID}"
    )
    assignment_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"{scope.lower()}|{principal_id.lower()}|{role_definition_id.lower()}",
        )
    )
    assignment_url = (
        f"{ARM_ROOT}{scope}/providers/Microsoft.Authorization/roleAssignments/"
        f"{assignment_id}?api-version=2022-04-01"
    )
    try:
        arm_request(
            "PUT",
            assignment_url,
            body={
                "properties": {
                    "principalId": principal_id,
                    "principalType": "ServicePrincipal",
                    "roleDefinitionId": role_definition_id,
                }
            },
            allowed_statuses=(200, 201),
        )
    except HttpResponseError as exc:
        if exc.status != 409:
            raise
    log("Granted Cognitive Services User to the OpenAI v1 Hosted Agent identity")


def _deploy_agent(
    *,
    toolbox_endpoint: str,
    agent_name: str,
    source_dir_name: str,
    description: str,
    environment_variables: dict[str, str],
) -> tuple[str, str, dict[str, Any]]:
    project_endpoint = env("FOUNDRY_PROJECT_ENDPOINT")
    source_dir = Path(__file__).resolve().parents[1] / "src" / source_dir_name
    code = _deterministic_agent_zip(source_dir)
    code_sha = hashlib.sha256(code).hexdigest()
    protocol_version = env("HOSTED_AGENT_RESPONSES_PROTOCOL_VERSION", "2.0.0")
    runtime = env("HOSTED_AGENT_RUNTIME", "python_3_13")
    metadata = {
        "description": description,
        "definition": {
            "kind": "hosted",
            "protocol_versions": [
                {"protocol": "responses", "version": protocol_version}
            ],
            "cpu": optional_env("HOSTED_AGENT_CPU", "1"),
            "memory": optional_env("HOSTED_AGENT_MEMORY", "2Gi"),
            "code_configuration": {
                "runtime": runtime,
                "entry_point": ["python", "main.py"],
                "dependency_resolution": "remote_build",
            },
            "environment_variables": {
                **environment_variables,
                "TOOLBOX_ENDPOINT": toolbox_endpoint,
            },
        },
    }
    content_type, multipart = _multipart(metadata, code, agent_name)
    token = get_access_token("https://ai.azure.com")
    common_headers = {
        "Foundry-Features": HOSTED_AGENT_FEATURES,
        "x-ms-code-zip-sha256": code_sha,
    }

    agent_path = f"agents/{quote_segment(agent_name)}?api-version={HOSTED_AGENT_API_VERSION}"
    agent_url = project_data_url(project_endpoint, agent_path)
    status, _ = foundry_request(
        "GET",
        agent_url,
        headers={"Foundry-Features": HOSTED_AGENT_FEATURES},
        allowed_statuses=(200, 404),
    )
    if status == 404:
        deploy_url = project_data_url(
            project_endpoint, f"agents?api-version={HOSTED_AGENT_API_VERSION}"
        )
        headers = {**common_headers, "x-ms-agent-name": agent_name}
        action = "Created"
    else:
        deploy_url = agent_url
        headers = common_headers
        action = "Updated"

    try:
        _, result = request_multipart_json(
            "POST",
            deploy_url,
            token=token,
            content_type=content_type,
            data=multipart,
            headers=headers,
            allowed_statuses=(200, 201, 202),
        )
    except HttpResponseError as exc:
        if exc.status != 409 or status != 404:
            raise
        warn("Hosted Agent was created concurrently; retrying as an update")
        _, result = request_multipart_json(
            "POST",
            agent_url,
            token=token,
            content_type=content_type,
            data=multipart,
            headers=common_headers,
            allowed_statuses=(200, 201, 202),
        )
        action = "Updated"

    version = _extract_version(result)
    if not version:
        raise AutomationError("Foundry did not return the Hosted Agent version")
    log(f"{action} Hosted Agent '{agent_name}' version {version}; waiting for activation")

    version_url = project_data_url(
        project_endpoint,
        f"agents/{quote_segment(agent_name)}/versions/{quote_segment(version)}"
        f"?api-version={HOSTED_AGENT_API_VERSION}",
    )
    timeout_seconds = int(optional_env("HOSTED_AGENT_DEPLOY_TIMEOUT_SECONDS", "900"))
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        _, details = foundry_request(
            "GET",
            version_url,
            headers={"Foundry-Features": HOSTED_AGENT_FEATURES},
            allowed_statuses=(200,),
        )
        provisioning_status = str(details.get("status", "")).lower()
        if provisioning_status == "active":
            endpoint_url = project_data_url(
                project_endpoint,
                f"agents/{quote_segment(agent_name)}/endpoint/protocols/openai/responses"
                f"?api-version={FOUNDRY_API_VERSION}",
            )
            log(f"Hosted Agent '{agent_name}' version {version} is active")
            return version, endpoint_url, details
        if provisioning_status == "failed":
            error_json = json.dumps(details.get("error"), ensure_ascii=False)
            raise AutomationError(
                f"Hosted Agent provisioning failed: {error_json}"
            )
        time.sleep(5)
    raise AutomationError(
        f"Hosted Agent version {version} did not become active within {timeout_seconds} seconds"
    )


def action() -> None:
    _wait_for_function()
    toolbox_version, toolbox_endpoint = _ensure_toolbox()
    set_azd_env("TOOLBOX_VERSION", toolbox_version)
    set_azd_env("TOOLBOX_ENDPOINT", toolbox_endpoint)

    agent_version, agent_endpoint, _ = _deploy_agent(
        toolbox_endpoint=toolbox_endpoint,
        agent_name=env("HOSTED_AGENT_NAME"),
        source_dir_name="hosted_agent",
        description="Hosted Agent using a custom OAuth Azure Functions MCP Toolbox",
        environment_variables={
            "AZURE_AI_MODEL_DEPLOYMENT_NAME": env("AZURE_AI_MODEL_DEPLOYMENT_NAME"),
        },
    )
    set_azd_env("HOSTED_AGENT_VERSION", agent_version)
    set_azd_env("HOSTED_AGENT_ENDPOINT", agent_endpoint)

    if bool_env("DEPLOY_OPENAI_V1_HOSTED_AGENT"):
        openai_v1_version, openai_v1_endpoint, details = _deploy_agent(
            toolbox_endpoint=toolbox_endpoint,
            agent_name=env("OPENAI_V1_HOSTED_AGENT_NAME"),
            source_dir_name="hosted_agent_openai_v1",
            description=(
                "Hosted Agent using a cross-account Azure OpenAI v1 model "
                "and a custom OAuth Azure Functions MCP Toolbox"
            ),
            environment_variables={
                "OPENAI_V1_MODEL_ENDPOINT": normalize_openai_v1_endpoint(
                    env("OPENAI_V1_MODEL_ENDPOINT")
                ),
                "OPENAI_V1_MODEL_DEPLOYMENT_NAME": env(
                    "OPENAI_V1_MODEL_DEPLOYMENT_NAME"
                ),
            },
        )
        principal_id = _extract_instance_principal_id(details)
        if not principal_id:
            raise AutomationError(
                "Foundry did not return an instance identity for the OpenAI v1 Hosted Agent"
            )
        _ensure_cognitive_services_user_role_assignment(
            env("OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID"),
            principal_id,
        )
        set_azd_env("OPENAI_V1_HOSTED_AGENT_VERSION", openai_v1_version)
        set_azd_env("OPENAI_V1_HOSTED_AGENT_ENDPOINT", openai_v1_endpoint)
        set_azd_env("OPENAI_V1_HOSTED_AGENT_PRINCIPAL_ID", principal_id)
    else:
        for obsolete in (
            "OPENAI_V1_HOSTED_AGENT_VERSION",
            "OPENAI_V1_HOSTED_AGENT_ENDPOINT",
            "OPENAI_V1_HOSTED_AGENT_PRINCIPAL_ID",
        ):
            unset_azd_env(obsolete)

    log("Toolbox and Hosted Agent deployment completed")


if __name__ == "__main__":
    main_guard(action)
