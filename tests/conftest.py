from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "hooks", ROOT / "src" / "mcp_server"):
    sys.path.insert(0, str(path))

os.environ.setdefault("MCP_ALLOWED_TENANT_ID", "tenant-id")
os.environ.setdefault("MCP_ALLOWED_SCOPES", "access_as_user")
