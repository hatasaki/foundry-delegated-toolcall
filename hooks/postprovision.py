"""Create the custom OAuth apps, connection, redirect URI, and Easy Auth."""

from __future__ import annotations

import datetime as dt
import time
import urllib.parse
import uuid
from typing import Any

from common import (
    ARM_ROOT,
    AutomationError,
    HttpResponseError,
    arm_request,
    bool_env,
    connection_resource_url,
    env,
    graph_request,
    log,
    main_guard,
    optional_env,
    run,
    set_azd_env,
    unset_azd_env,
)

_OBSOLETE_VALUES = (
    "FORCE_RECREATE_OAUTH_CONNECTION",
    "MCP_ALLOW_ANONYMOUS_DISCOVERY",
    "MCP_HEALTH_URL",
)


def _ci_get(mapping: dict[str, Any], key: str, default: Any = None) -> Any:
    target = key.lower()
    for candidate, value in mapping.items():
        if candidate.lower() == target:
            return value
    return default


def _graph_collection(path: str, query: dict[str, str]) -> list[dict[str, Any]]:
    url = f"https://graph.microsoft.com/v1.0/{path}?{urllib.parse.urlencode(query)}"
    _, payload = graph_request("GET", url, allowed_statuses=(200,))
    values = payload.get("value", []) if isinstance(payload, dict) else []
    return [item for item in values if isinstance(item, dict)]


def _find_application(
    display_name: str,
    configured_client_id: str,
    configured_variable: str,
) -> dict[str, Any] | None:
    select = "id,appId,displayName,api,web,requiredResourceAccess,passwordCredentials"
    if configured_client_id:
        matches = _graph_collection(
            "applications",
            {"$filter": f"appId eq '{configured_client_id}'", "$select": select},
        )
        if matches:
            return matches[0]
        raise AutomationError(
            f"{configured_variable} '{configured_client_id}' was not found in this tenant"
        )
    escaped_name = display_name.replace("'", "''")
    matches = _graph_collection(
        "applications",
        {"$filter": f"displayName eq '{escaped_name}'", "$select": select},
    )
    if len(matches) > 1:
        raise AutomationError(f"Multiple Entra applications are named '{display_name}'")
    return matches[0] if matches else None


def _ensure_application(
    display_name: str,
    configured_client_id: str,
    configured_variable: str,
) -> dict[str, Any]:
    application = _find_application(
        display_name,
        configured_client_id,
        configured_variable,
    )
    if application:
        log(f"Reusing Entra application '{display_name}' ({application['appId']})")
        return application
    _, application = graph_request(
        "POST",
        "applications",
        body={"displayName": display_name, "signInAudience": "AzureADMyOrg"},
        allowed_statuses=(201,),
    )
    log(f"Created Entra application '{display_name}' ({application['appId']})")
    return application


def _refresh_application(object_id: str) -> dict[str, Any]:
    _, result = graph_request(
        "GET",
        (
            f"applications/{object_id}?$select=id,appId,displayName,api,web,"
            "requiredResourceAccess,passwordCredentials"
        ),
        allowed_statuses=(200,),
    )
    return result


def _ensure_service_principal(app_id: str) -> dict[str, Any]:
    for attempt in range(6):
        matches = _graph_collection(
            "servicePrincipals",
            {"$filter": f"appId eq '{app_id}'", "$select": "id,appId,displayName"},
        )
        if matches:
            return matches[0]
        try:
            _, principal = graph_request(
                "POST",
                "servicePrincipals",
                body={"appId": app_id},
                allowed_statuses=(201,),
            )
            return principal
        except HttpResponseError as exc:
            if exc.status not in {400, 404} or attempt == 5:
                raise
            time.sleep(2)
    raise AutomationError(f"Unable to create a service principal for application {app_id}")


def _configure_api_application(
    application: dict[str, Any], scope_name: str
) -> tuple[dict[str, Any], str]:
    app_id = application["appId"]
    api = application.get("api") if isinstance(application.get("api"), dict) else {}
    existing_scopes = [
        item for item in api.get("oauth2PermissionScopes", []) if isinstance(item, dict)
    ]
    matching_scope = next(
        (
            item
            for item in existing_scopes
            if item.get("value") == scope_name
        ),
        None,
    )
    scope_id = str(
        matching_scope.get("id")
        if matching_scope
        else uuid.uuid5(uuid.NAMESPACE_URL, f"api://{app_id}/{scope_name}")
    )
    scope = {
        "adminConsentDescription": "Access the MCP API on behalf of the signed-in user",
        "adminConsentDisplayName": "Access the MCP API as a user",
        "id": scope_id,
        "isEnabled": True,
        "type": "User",
        "userConsentDescription": "Access the MCP API on your behalf",
        "userConsentDisplayName": "Access the MCP API as you",
        "value": scope_name,
    }
    obsolete_enabled_scopes = [
        item
        for item in existing_scopes
        if item.get("value") != scope_name and item.get("isEnabled", False)
    ]
    if obsolete_enabled_scopes:
        disabled_scopes = [
            {**item, "isEnabled": False}
            for item in existing_scopes
        ]
        graph_request(
            "PATCH",
            f"applications/{application['id']}",
            body={
                "api": {
                    "requestedAccessTokenVersion": 1,
                    "oauth2PermissionScopes": disabled_scopes,
                    "preAuthorizedApplications": [],
                }
            },
            allowed_statuses=(204,),
        )
        log("Disabled obsolete MCP API scopes before replacing them")
    graph_request(
        "PATCH",
        f"applications/{application['id']}",
        body={
            "identifierUris": [f"api://{app_id}"],
            "api": {
                # v1 preserves api://<appId> in aud, matching the OAuth scope.
                "requestedAccessTokenVersion": 1,
                "oauth2PermissionScopes": [scope],
                "preAuthorizedApplications": api.get("preAuthorizedApplications", []),
            },
            "web": {
                "redirectUris": [],
                "implicitGrantSettings": {
                    "enableAccessTokenIssuance": False,
                    "enableIdTokenIssuance": False,
                },
            },
        },
        allowed_statuses=(204,),
    )
    return _refresh_application(application["id"]), scope_id


def _configure_oauth_client(
    application: dict[str, Any],
    api_app_id: str,
    scope_id: str,
) -> dict[str, Any]:
    web = application.get("web") if isinstance(application.get("web"), dict) else {}
    graph_request(
        "PATCH",
        f"applications/{application['id']}",
        body={
            "requiredResourceAccess": [
                {
                    "resourceAppId": api_app_id,
                    "resourceAccess": [{"id": scope_id, "type": "Scope"}],
                }
            ],
            "web": {
                "redirectUris": web.get("redirectUris", []),
                "implicitGrantSettings": {
                    "enableAccessTokenIssuance": False,
                    "enableIdTokenIssuance": False,
                },
            },
        },
        allowed_statuses=(204,),
    )
    return _refresh_application(application["id"])


def _ensure_admin_consent(client_sp_id: str, resource_sp_id: str, scope_name: str) -> None:
    grants = _graph_collection(
        "oauth2PermissionGrants",
        {
            "$filter": (
                f"clientId eq '{client_sp_id}' and resourceId eq '{resource_sp_id}' "
                "and consentType eq 'AllPrincipals'"
            )
        },
    )
    if grants:
        grant = grants[0]
        scopes = set(str(grant.get("scope", "")).split())
        if scope_name not in scopes:
            scopes.add(scope_name)
            graph_request(
                "PATCH",
                f"oauth2PermissionGrants/{grant['id']}",
                body={"scope": " ".join(sorted(scopes))},
                allowed_statuses=(204,),
            )
    else:
        graph_request(
            "POST",
            "oauth2PermissionGrants",
            body={
                "clientId": client_sp_id,
                "consentType": "AllPrincipals",
                "resourceId": resource_sp_id,
                "scope": scope_name,
            },
            allowed_statuses=(201,),
        )
    log("Granted tenant-wide admin consent for the delegated MCP scope")


def _new_client_secret(application_object_id: str) -> str:
    expires = dt.datetime.now(dt.UTC) + dt.timedelta(days=365)
    _, result = graph_request(
        "POST",
        f"applications/{application_object_id}/addPassword",
        body={
            "passwordCredential": {
                "displayName": "Microsoft Foundry custom OAuth passthrough",
                "endDateTime": expires.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            }
        },
        allowed_statuses=(200,),
    )
    secret = result.get("secretText") if isinstance(result, dict) else None
    if not isinstance(secret, str) or not secret:
        raise AutomationError("Microsoft Graph did not return the OAuth client secret")
    return secret


def _connection_matches(
    connection: dict[str, Any],
    target: str,
    client_id: str,
    requested_scope: str,
) -> bool:
    properties = connection.get("properties") if isinstance(connection, dict) else None
    if not isinstance(properties, dict):
        return False
    credentials = _ci_get(properties, "credentials", {})
    scopes = _ci_get(properties, "scopes", [])
    client_matches = not isinstance(credentials, dict) or not credentials or (
        str(_ci_get(credentials, "clientId", "")).lower() == client_id.lower()
    )
    return all(
        (
            str(_ci_get(properties, "authType", "")).lower() == "oauth2",
            str(_ci_get(properties, "category", "")).lower() == "remotetool",
            str(_ci_get(properties, "target", "")).rstrip("/") == target.rstrip("/"),
            client_matches,
            isinstance(scopes, list)
            and requested_scope in scopes
            and "offline_access" in scopes,
        )
    )


def _get_connection(url: str) -> dict[str, Any] | None:
    status, result = arm_request("GET", url, allowed_statuses=(200, 404))
    return result if status == 200 and isinstance(result, dict) else None


def _connection_redirect_url(connection: dict[str, Any]) -> str:
    properties = connection.get("properties", {}) if isinstance(connection, dict) else {}
    return str(
        _ci_get(properties, "redirectUrl", "")
        or _ci_get(properties, "oauthRedirectUrl", "")
    )


def _ensure_oauth_connection(
    project_resource_id: str,
    project_endpoint: str,
    connection_name: str,
    target: str,
    tenant_id: str,
    api_app_id: str,
    client_app: dict[str, Any],
    scope_name: str,
) -> tuple[dict[str, Any], str]:
    url = connection_resource_url(project_resource_id, connection_name)
    requested_scope = f"api://{api_app_id}/{scope_name}"
    existing = _get_connection(url)
    force = bool_env("FORCE_RECREATE_MCP_CONNECTION")
    if existing and not force and _connection_matches(
        existing,
        target,
        client_app["appId"],
        requested_scope,
    ):
        redirect = _connection_redirect_url(existing)
        if redirect:
            log(f"Reusing custom OAuth connection '{connection_name}'")
            return existing, redirect

    secret = _new_client_secret(client_app["id"])
    authority = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0"
    try:
        run(
            [
                "azd",
                "ai",
                "connection",
                "create",
                connection_name,
                "--kind",
                "remote-tool",
                "--target",
                target,
                "--auth-type",
                "oauth2",
                "--authorization-url",
                f"{authority}/authorize",
                "--token-url",
                f"{authority}/token",
                "--refresh-url",
                f"{authority}/token",
                "--client-id",
                client_app["appId"],
                "--client-secret",
                secret,
                "--scopes",
                f"{requested_scope},offline_access,openid",
                "--project-endpoint",
                project_endpoint,
                "--force",
                "--no-prompt",
            ]
        )
    finally:
        secret = ""

    connection = _get_connection(url)
    if not connection or not _connection_matches(
        connection,
        target,
        client_app["appId"],
        requested_scope,
    ):
        raise AutomationError("Foundry did not persist the expected custom OAuth2 connection")
    for _ in range(10):
        redirect = _connection_redirect_url(connection)
        if redirect:
            log(f"Created custom OAuth connection '{connection_name}'")
            return connection, redirect
        time.sleep(2)
        connection = _get_connection(url) or connection
    raise AutomationError("Foundry OAuth connection did not return a redirect URL")


def _add_redirect_uri(application: dict[str, Any], redirect_url: str) -> None:
    web = application.get("web") if isinstance(application.get("web"), dict) else {}
    redirect_uris = sorted({*web.get("redirectUris", []), redirect_url})
    graph_request(
        "PATCH",
        f"applications/{application['id']}",
        body={
            "web": {
                "redirectUris": redirect_uris,
                "implicitGrantSettings": {
                    "enableAccessTokenIssuance": False,
                    "enableIdTokenIssuance": False,
                },
            }
        },
        allowed_statuses=(204,),
    )
    log("Registered the Foundry OAuth redirect URI on the client application")


def _update_function_settings(site_root: str, updates: dict[str, str]) -> None:
    list_url = f"{site_root}/config/appsettings/list?api-version=2024-04-01"
    _, current = arm_request("POST", list_url, body={}, allowed_statuses=(200,))
    properties = current.get("properties", {}) if isinstance(current, dict) else {}
    for unsupported in (
        "AzureWebJobsFeatureFlags",
        "ENABLE_ORYX_BUILD",
        "FUNCTIONS_WORKER_RUNTIME",
        "MCP_ALLOW_ANONYMOUS_DISCOVERY",
        "SCM_DO_BUILD_DURING_DEPLOYMENT",
    ):
        properties.pop(unsupported, None)
    properties.update(updates)
    settings_url = f"{site_root}/config/appsettings?api-version=2024-04-01"
    arm_request("PUT", settings_url, body={"properties": properties}, allowed_statuses=(200,))


def _configure_easy_auth(
    subscription_id: str,
    resource_group: str,
    function_name: str,
    tenant_id: str,
    api_app_id: str,
    oauth_client_app_id: str,
    scope_name: str,
) -> None:
    site_root = (
        f"{ARM_ROOT}/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.Web/sites/{function_name}"
    )
    identifier_uri = f"api://{api_app_id}"
    auth_url = f"{site_root}/config/authsettingsV2?api-version=2024-04-01"
    arm_request(
        "PUT",
        auth_url,
        body={
            "properties": {
                "platform": {"enabled": True, "runtimeVersion": "~1"},
                "globalValidation": {
                    "requireAuthentication": True,
                    "unauthenticatedClientAction": "Return401",
                },
                "httpSettings": {
                    "requireHttps": True,
                    "routes": {"apiPrefix": "/.auth"},
                    "forwardProxy": {"convention": "NoProxy"},
                },
                "identityProviders": {
                    "azureActiveDirectory": {
                        "enabled": True,
                        "registration": {
                            "openIdIssuer": (
                                f"https://login.microsoftonline.com/{tenant_id}/v2.0"
                            ),
                            "clientId": api_app_id,
                        },
                        "validation": {
                            "allowedAudiences": [identifier_uri, api_app_id],
                            "jwtClaimChecks": {
                                "allowedClientApplications": [oauth_client_app_id],
                            },
                        },
                        "isAutoProvisioned": False,
                    }
                },
                "login": {"tokenStore": {"enabled": False}},
            }
        },
        allowed_statuses=(200, 201),
    )
    _update_function_settings(
        site_root,
        {
            "AZURE_TENANT_ID": tenant_id,
            "MCP_ALLOWED_TENANT_ID": tenant_id,
            "MCP_API_APP_CLIENT_ID": api_app_id,
            "MCP_ALLOWED_AUDIENCES": f"{identifier_uri},{api_app_id}",
            "MCP_SCOPE_NAME": scope_name,
            "MCP_ALLOWED_SCOPES": scope_name,
            "WEBSITE_AUTH_PRM_DEFAULT_WITH_SCOPES": (
                f"{identifier_uri}/{scope_name}"
            ),
            "AzureFunctionsJobHost__extensions__mcp__system__webhookAuthorizationLevel": (
                "Anonymous"
            ),
        },
    )
    log("Configured Easy Auth Return401 for every MCP request")


def action() -> None:
    subscription_id = env("AZURE_SUBSCRIPTION_ID")
    tenant_id = env("AZURE_TENANT_ID")
    project_endpoint = env("FOUNDRY_PROJECT_ENDPOINT")
    project_resource_id = env("FOUNDRY_PROJECT_RESOURCE_ID")
    function_name = env("AZURE_FUNCTION_NAME")
    resource_group = env("AZURE_RESOURCE_GROUP")
    function_url = env("MCP_FUNCTION_URL")
    scope_name = env("MCP_SCOPE_NAME")
    connection_name = env("MCP_CONNECTION_NAME")

    api_app = _ensure_application(
        env("MCP_API_APP_NAME"),
        optional_env("MCP_API_APP_CLIENT_ID"),
        "MCP_API_APP_CLIENT_ID",
    )
    api_app, scope_id = _configure_api_application(api_app, scope_name)
    api_sp = _ensure_service_principal(api_app["appId"])

    client_app = _ensure_application(
        env("MCP_OAUTH_CLIENT_APP_NAME"),
        optional_env("MCP_OAUTH_CLIENT_ID"),
        "MCP_OAUTH_CLIENT_ID",
    )
    client_app = _configure_oauth_client(client_app, api_app["appId"], scope_id)
    client_sp = _ensure_service_principal(client_app["appId"])
    _ensure_admin_consent(client_sp["id"], api_sp["id"], scope_name)

    connection, redirect_url = _ensure_oauth_connection(
        project_resource_id,
        project_endpoint,
        connection_name,
        function_url,
        tenant_id,
        api_app["appId"],
        client_app,
        scope_name,
    )
    _add_redirect_uri(client_app, redirect_url)
    _configure_easy_auth(
        subscription_id,
        resource_group,
        function_name,
        tenant_id,
        api_app["appId"],
        client_app["appId"],
        scope_name,
    )

    generated = {
        "MCP_API_APP_CLIENT_ID": api_app["appId"],
        "MCP_API_APP_OBJECT_ID": api_app["id"],
        "MCP_API_IDENTIFIER_URI": f"api://{api_app['appId']}",
        "MCP_SCOPE_ID": scope_id,
        "MCP_OAUTH_CLIENT_ID": client_app["appId"],
        "MCP_OAUTH_CLIENT_APP_OBJECT_ID": client_app["id"],
        "MCP_PROJECT_CONNECTION_ID": (
            connection.get("id")
            if isinstance(connection, dict) and connection.get("id")
            else f"{project_resource_id}/connections/{connection_name}"
        ),
        "MCP_OAUTH_REDIRECT_URI": redirect_url,
    }
    for name, value in generated.items():
        set_azd_env(name, str(value))
    for obsolete in _OBSOLETE_VALUES:
        unset_azd_env(obsolete)
    log("Custom OAuth passthrough apps, connection, redirect URI, and Easy Auth are ready")


if __name__ == "__main__":
    main_guard(action)
