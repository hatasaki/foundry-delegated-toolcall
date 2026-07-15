"""Shared, dependency-free helpers for azd lifecycle automation."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
ARM_ROOT = "https://management.azure.com"
ARM_CONNECTION_API_VERSION = "2025-04-01-preview"
ARM_PROJECT_API_VERSIONS = ("2025-06-01", "2025-04-01-preview")
FOUNDRY_API_VERSION = "v1"
HOSTED_AGENT_API_VERSION = "2025-11-15-preview"
HOSTED_AGENT_FEATURES = "CodeAgents=V1Preview,HostedAgents=V1Preview"


class AutomationError(RuntimeError):
    """Actionable lifecycle automation failure."""


class HttpResponseError(AutomationError):
    def __init__(self, method: str, url: str, status: int, response_body: str) -> None:
        self.method = method
        self.url = url
        self.status = status
        self.response_body = response_body
        super().__init__(f"{method} {url} returned HTTP {status}: {response_body[:1000]}")


@dataclass(frozen=True, slots=True)
class FoundryProjectParts:
    account_name: str
    project_name: str


def log(message: str) -> None:
    print(f"[foundry-mcp] {message}", flush=True)


def warn(message: str) -> None:
    print(f"[foundry-mcp] WARNING: {message}", file=sys.stderr, flush=True)


def fail(message: str) -> None:
    raise AutomationError(message)


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def run(
    args: list[str],
    *,
    input_text: str | None = None,
    check: bool = True,
    cwd: Path | None = None,
) -> str:
    executable = shutil.which(args[0]) if not Path(args[0]).is_absolute() else args[0]
    if not executable:
        raise AutomationError(f"Required command '{args[0]}' was not found on PATH")
    command = [executable, *args[1:]]
    if os.name == "nt" and Path(executable).suffix.lower() in {".bat", ".cmd"}:
        # CreateProcess cannot execute batch files directly. Avoid shell=True;
        # cmd.exe receives each argument through subprocess' Windows quoting.
        command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", *command]
    try:
        completed = subprocess.run(
            command,
            input=input_text,
            capture_output=True,
            check=False,
            cwd=str(cwd or ROOT),
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise AutomationError(f"Unable to execute {args[0]}: {exc}") from exc

    if check and completed.returncode != 0:
        details = (completed.stderr or completed.stdout).strip()
        raise AutomationError(f"{args[0]} failed with exit code {completed.returncode}: {details}")
    return completed.stdout.strip()


def run_json(args: list[str], *, cwd: Path | None = None) -> Any:
    output = run(args, cwd=cwd)
    if not output:
        return None
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise AutomationError(f"{args[0]} returned invalid JSON") from exc


def env(name: str, default: str | None = None) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        if default is None:
            raise AutomationError(f"Required environment variable {name} is not set")
        return default
    return value.strip()


def optional_env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def bool_env(name: str, default: bool = False) -> bool:
    value = optional_env(name)
    if not value:
        return default
    if value.lower() in {"1", "true", "yes", "on"}:
        return True
    if value.lower() in {"0", "false", "no", "off"}:
        return False
    raise AutomationError(f"{name} must be true or false")


def set_azd_env(name: str, value: str) -> None:
    """Persist a non-secret value and update the current hook process."""

    if "SECRET" in name.upper():
        raise AutomationError(
            f"Refusing to persist secret-like value {name} in the azd environment"
        )
    run(["azd", "env", "set", name, value])
    os.environ[name] = value


def unset_azd_env(name: str) -> None:
    """Remove an obsolete non-secret value from the active azd environment."""

    env_help = run(["azd", "env", "--help"])
    if re.search(r"(?m)^\s+unset\s+:", env_help):
        run(["azd", "env", "unset", name])
    else:
        environment_name = optional_env("AZURE_ENV_NAME")
        if not environment_name:
            environment_name = run(["azd", "env", "get-value", "AZURE_ENV_NAME"])
        environment_file = ROOT / ".azure" / environment_name / ".env"
        if environment_file.is_file():
            original = environment_file.read_text(encoding="utf-8")
            pattern = re.compile(rf"(?m)^(?:export\s+)?{re.escape(name)}=.*(?:\r?\n|$)")
            updated = pattern.sub("", original)
            if updated != original:
                environment_file.write_text(updated, encoding="utf-8")
    os.environ.pop(name, None)


def set_default(name: str, value: str) -> str:
    existing = optional_env(name)
    if existing:
        return existing
    set_azd_env(name, value)
    return value


def parse_version(text: str) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        return ()
    return tuple(int(part) for part in match.groups(default="0"))


def require_command_version(command: str, args: list[str], minimum: tuple[int, ...]) -> None:
    if not command_exists(command):
        raise AutomationError(f"Required command '{command}' was not found on PATH")
    output = run([command, *args])
    actual = parse_version(output)
    if not actual or actual < minimum:
        expected = ".".join(str(part) for part in minimum)
        raise AutomationError(f"{command} {expected} or later is required; detected: {output}")


def get_access_token(resource: str) -> str:
    result: Any = None
    if command_exists("az"):
        try:
            result = run_json(
                [
                    "az",
                    "account",
                    "get-access-token",
                    "--resource",
                    resource,
                    "--output",
                    "json",
                ]
            )
        except AutomationError:
            result = None
    token = result.get("accessToken") if isinstance(result, dict) else None
    if not token:
        tenant_id = optional_env("AZURE_TENANT_ID")
        scope = f"{resource.rstrip('/')}/.default"
        args = ["azd", "auth", "token", "--scope", scope, "--no-prompt", "--output", "json"]
        if tenant_id:
            args.extend(["--tenant-id", tenant_id])
        result = run_json(args)
        token = result.get("token") if isinstance(result, dict) else None
    if not isinstance(token, str) or not token:
        raise AutomationError(f"Azure authentication did not return an access token for {resource}")
    return token


def request_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: Any | None = None,
    headers: dict[str, str] | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201, 202),
) -> tuple[int, Any]:
    request_headers = {
        "Accept": "application/json",
        "User-Agent": "foundry-mcp-passthrough-azd/1.0",
        **(headers or {}),
    }
    if token:
        request_headers["Authorization"] = f"Bearer {token}"

    data = None
    if body is not None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")

    request = urllib.request.Request(url, data=data, headers=request_headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
    except urllib.error.URLError as exc:
        raise AutomationError(f"Unable to reach {url}: {exc.reason}") from exc

    text = raw.decode("utf-8", errors="replace") if raw else ""
    if status not in allowed_statuses:
        raise HttpResponseError(method.upper(), url, status, text)
    if not text:
        return status, None
    try:
        return status, json.loads(text)
    except json.JSONDecodeError as exc:
        raise AutomationError(f"{method.upper()} {url} returned invalid JSON") from exc


def request_multipart_json(
    method: str,
    url: str,
    *,
    token: str,
    content_type: str,
    data: bytes,
    headers: dict[str, str] | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201, 202),
) -> tuple[int, Any]:
    request_headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Content-Type": content_type,
        "User-Agent": "foundry-mcp-passthrough-azd/1.0",
        **(headers or {}),
    }
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read()
    except urllib.error.URLError as exc:
        raise AutomationError(f"Unable to reach {url}: {exc.reason}") from exc

    text = raw.decode("utf-8", errors="replace") if raw else ""
    if status not in allowed_statuses:
        raise HttpResponseError(method.upper(), url, status, text)
    try:
        return status, json.loads(text) if text else None
    except json.JSONDecodeError as exc:
        raise AutomationError(f"{method.upper()} {url} returned invalid JSON") from exc


def graph_request(
    method: str,
    path: str,
    *,
    body: Any | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201, 202, 204),
) -> tuple[int, Any]:
    url = path if path.startswith("https://") else f"{GRAPH_ROOT}/{path.lstrip('/')}"
    return request_json(
        method,
        url,
        token=get_access_token("https://graph.microsoft.com"),
        body=body,
        allowed_statuses=allowed_statuses,
    )


def arm_request(
    method: str,
    url: str,
    *,
    body: Any | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201, 202, 204),
) -> tuple[int, Any]:
    return request_json(
        method,
        url,
        token=get_access_token("https://management.azure.com"),
        body=body,
        allowed_statuses=allowed_statuses,
    )


def foundry_request(
    method: str,
    url: str,
    *,
    body: Any | None = None,
    headers: dict[str, str] | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201, 202, 204),
) -> tuple[int, Any]:
    return request_json(
        method,
        url,
        token=get_access_token("https://ai.azure.com"),
        body=body,
        headers=headers,
        allowed_statuses=allowed_statuses,
    )


def parse_foundry_project_endpoint(endpoint: str) -> FoundryProjectParts:
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise AutomationError("FOUNDRY_PROJECT_ENDPOINT must be an HTTPS URL")
    if not parsed.hostname.endswith(".services.ai.azure.com"):
        raise AutomationError(
            "FOUNDRY_PROJECT_ENDPOINT must use the <account>.services.ai.azure.com host"
        )
    segments = [urllib.parse.unquote(segment) for segment in parsed.path.split("/") if segment]
    try:
        projects_index = segments.index("projects")
        project_name = segments[projects_index + 1]
    except (ValueError, IndexError) as exc:
        raise AutomationError(
            "FOUNDRY_PROJECT_ENDPOINT must end with /api/projects/<project>"
        ) from exc
    return FoundryProjectParts(
        account_name=parsed.hostname.removesuffix(".services.ai.azure.com").split(".")[0],
        project_name=project_name,
    )


def quote_segment(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def resolve_project_resource_id(endpoint: str, subscription_id: str) -> str:
    configured = optional_env("FOUNDRY_PROJECT_RESOURCE_ID")
    if configured:
        project_id = configured.rstrip("/")
        for api_version in ARM_PROJECT_API_VERSIONS:
            url = f"{ARM_ROOT}{project_id}?api-version={api_version}"
            try:
                arm_request("GET", url, allowed_statuses=(200,))
                return project_id
            except HttpResponseError as exc:
                if exc.status == 404:
                    continue
                raise
        raise AutomationError(f"FOUNDRY_PROJECT_RESOURCE_ID was not found: {project_id}")

    parts = parse_foundry_project_endpoint(endpoint)
    accounts_url = (
        f"{ARM_ROOT}/subscriptions/{subscription_id}/providers/"
        "Microsoft.CognitiveServices/accounts?api-version=2025-06-01"
    )
    _, accounts_payload = arm_request("GET", accounts_url, allowed_statuses=(200,))
    accounts = accounts_payload.get("value", []) if isinstance(accounts_payload, dict) else []
    matching = [
        item
        for item in (accounts or [])
        if isinstance(item, dict)
        and str(item.get("name", "")).lower() == parts.account_name.lower()
    ]
    if len(matching) != 1:
        raise AutomationError(
            "Unable to resolve the Foundry account from FOUNDRY_PROJECT_ENDPOINT. "
            "Set FOUNDRY_PROJECT_RESOURCE_ID to the full ARM project resource ID."
        )
    project_id = f"{matching[0]['id'].rstrip('/')}/projects/{parts.project_name}"

    for api_version in ARM_PROJECT_API_VERSIONS:
        url = f"{ARM_ROOT}{project_id}?api-version={api_version}"
        try:
            arm_request("GET", url, allowed_statuses=(200,))
            return project_id
        except HttpResponseError as exc:
            if exc.status == 404:
                continue
            raise
    raise AutomationError(
        f"Foundry project '{parts.project_name}' was not found below account '{parts.account_name}'"
    )


def connection_resource_url(project_resource_id: str, connection_name: str) -> str:
    return (
        f"{ARM_ROOT}{project_resource_id.rstrip('/')}/connections/{quote_segment(connection_name)}"
        f"?api-version={ARM_CONNECTION_API_VERSION}"
    )


def project_data_url(endpoint: str, relative_path: str) -> str:
    return f"{endpoint.rstrip('/')}/{relative_path.lstrip('/')}"


def normalize_openai_v1_endpoint(endpoint: str) -> str:
    """Validate and normalize a full Azure OpenAI v1 endpoint."""

    parsed = urllib.parse.urlparse(endpoint.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not parsed.path.rstrip("/").endswith("/openai/v1")
    ):
        raise AutomationError(
            "OPENAI_V1_MODEL_ENDPOINT must be an HTTPS URL ending in /openai/v1/"
        )
    return endpoint.strip().rstrip("/") + "/"


def cognitive_services_account_subscription_id(resource_id: str) -> str:
    """Validate a Cognitive Services account resource ID and return its subscription."""

    segments = [segment for segment in resource_id.strip().strip("/").split("/") if segment]
    if (
        len(segments) != 8
        or segments[0].lower() != "subscriptions"
        or segments[2].lower() != "resourcegroups"
        or segments[4].lower() != "providers"
        or segments[5].lower() != "microsoft.cognitiveservices"
        or segments[6].lower() != "accounts"
        or not all((segments[1], segments[3], segments[7]))
    ):
        raise AutomationError(
            "OPENAI_V1_MODEL_ACCOUNT_RESOURCE_ID must identify a "
            "Microsoft.CognitiveServices/accounts resource"
        )
    return segments[1]


def validate_resource_name(value: str, name: str, *, max_length: int = 64) -> None:
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", value):
        raise AutomationError(f"{name} contains unsupported characters: {value}")
    if len(value) > max_length:
        raise AutomationError(f"{name} must contain at most {max_length} characters")


def main_guard(action: Any) -> None:
    try:
        action()
    except AutomationError as exc:
        print(f"[foundry-mcp] ERROR: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1) from exc
