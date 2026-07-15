from __future__ import annotations

import pytest

import common
from common import (
    AutomationError,
    cognitive_services_account_subscription_id,
    normalize_openai_v1_endpoint,
    parse_foundry_project_endpoint,
    parse_version,
    set_azd_env,
    unset_azd_env,
)


def test_parse_foundry_endpoint() -> None:
    parts = parse_foundry_project_endpoint(
        "https://contoso.services.ai.azure.com/api/projects/delegated-tools"
    )
    assert parts.account_name == "contoso"
    assert parts.project_name == "delegated-tools"


def test_reject_non_foundry_endpoint() -> None:
    with pytest.raises(AutomationError):
        parse_foundry_project_endpoint("https://example.com/api/projects/demo")


def test_parse_cli_version() -> None:
    assert parse_version("azd version 1.27.0 (commit abc)") == (1, 27, 0)


def test_secret_like_values_are_never_persisted_to_azd() -> None:
    with pytest.raises(AutomationError):
        set_azd_env("EXAMPLE_CLIENT_SECRET", "do-not-write")


def test_unset_azd_env_supports_cli_without_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    environment_file = tmp_path / ".azure" / "test" / ".env"
    environment_file.parent.mkdir(parents=True)
    environment_file.write_text('KEEP="yes"\nOBSOLETE="value"\n', encoding="utf-8")
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setenv("AZURE_ENV_NAME", "test")
    monkeypatch.setattr(common, "run", lambda _args: "Available Commands\n  set : set")

    unset_azd_env("OBSOLETE")

    assert environment_file.read_text(encoding="utf-8") == 'KEEP="yes"\n'


def test_normalize_openai_v1_endpoint() -> None:
    assert normalize_openai_v1_endpoint(
        "https://models.example.com/openai/v1"
    ) == "https://models.example.com/openai/v1/"
    assert normalize_openai_v1_endpoint(
        "https://gateway.example.com/foundry/openai/v1"
    ) == "https://gateway.example.com/foundry/openai/v1/"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://models.example.com/openai/v1/",
        "https://models.example.com/",
        "https://models.example.com/openai/v1/?api-version=preview",
    ],
)
def test_reject_invalid_openai_v1_endpoint(endpoint: str) -> None:
    with pytest.raises(AutomationError, match="OPENAI_V1_MODEL_ENDPOINT"):
        normalize_openai_v1_endpoint(endpoint)


def test_parse_cognitive_services_account_resource_id() -> None:
    resource_id = (
        "/subscriptions/target-subscription/resourceGroups/model-rg/providers/"
        "Microsoft.CognitiveServices/accounts/model-account"
    )
    assert cognitive_services_account_subscription_id(resource_id) == "target-subscription"
