from __future__ import annotations

import pytest

import common
from common import (
    AutomationError,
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
