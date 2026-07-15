from __future__ import annotations

import hashlib
import zipfile
from io import BytesIO
from pathlib import Path

from postdeploy import (
    _deterministic_agent_zip,
    _extract_version,
    _toolbox_version_matches,
)


def test_agent_zip_is_flat_and_deterministic(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("example==1\n", encoding="utf-8")

    first = _deterministic_agent_zip(tmp_path)
    second = _deterministic_agent_zip(tmp_path)

    assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
    with zipfile.ZipFile(BytesIO(first)) as archive:
        assert archive.namelist() == ["main.py", "requirements.txt"]


def test_extract_agent_version_from_envelope() -> None:
    assert _extract_version({"versions": {"latest": {"version": "7"}}}) == "7"
    assert _extract_version({"version": "8"}) == "8"


def test_toolbox_definition_match_accepts_full_connection_id() -> None:
    connection_id = (
        "/subscriptions/s/resourceGroups/r/providers/x/accounts/a/projects/p/"
        "connections/mcpconn"
    )
    toolbox = {
        "tools": [
            {
                "type": "mcp",
                "server_label": "funcmcp",
                "server_url": "https://func.azurewebsites.net/runtime/webhooks/mcp",
                "project_connection_id": connection_id,
                "require_approval": "never",
            }
        ]
    }
    assert _toolbox_version_matches(
        toolbox,
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "mcpconn",
        connection_id,
    )


def test_toolbox_connection_attachment_match() -> None:
    assert _toolbox_version_matches(
        {"connections": [{"name": "mcpconn"}]},
        "https://func.azurewebsites.net/runtime/webhooks/mcp",
        "mcpconn",
        "/projects/p/connections/mcpconn",
    )
