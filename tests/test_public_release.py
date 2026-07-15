from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_CONFIGURATION_FILES = (
    ROOT / ".env.example",
    ROOT / ".github" / "copilot-instructions.md",
    ROOT / ".vscode" / "mcp.json",
    ROOT / "README.md",
    ROOT / "foundry-hosted-agent-mcp-passthrough-spec.md",
    ROOT / "src" / "hosted_agent" / ".env.example",
    ROOT / "src" / "hosted_agent_openai_v1" / ".env.example",
    ROOT / "src" / "mcp_server" / "local.settings.json.example",
)

FORBIDDEN_PUBLIC_PATTERNS = {
    "UUID/GUID": re.compile(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    ),
    "Application Insights key": re.compile(r"InstrumentationKey=", re.IGNORECASE),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "personal home path": re.compile(r"(?:[A-Za-z]:\\Users\\[^\\]+|/Users/[^/]+)"),
    "corporate email": re.compile(
        r"[A-Za-z0-9._%+-]+@microsoft\.com\b",
        re.IGNORECASE,
    ),
    "concrete Foundry endpoint": re.compile(
        r"https://(?!<account>)[A-Za-z0-9.-]+\.services\.ai\.azure\.com/"
        r"api/projects/(?!<project>)[A-Za-z0-9._-]+",
        re.IGNORECASE,
    ),
    "concrete Function endpoint": re.compile(
        r"https://(?!<function>)[A-Za-z0-9.-]+\.azurewebsites\.net",
        re.IGNORECASE,
    ),
    "concrete OpenAI v1 endpoint": re.compile(
        r"https://(?!<target-account>)[A-Za-z0-9.-]+\.openai\.azure\.com/openai/v1/",
        re.IGNORECASE,
    ),
    "concrete consent redirect": re.compile(
        r"https://global\.consent\.azure-apim\.net/redirect/"
        r"(?!<connection-specific-id>)[A-Za-z0-9]{8,}",
        re.IGNORECASE,
    ),
}


def test_public_configuration_contains_no_environment_specific_values() -> None:
    findings: list[str] = []
    for path in PUBLIC_CONFIGURATION_FILES:
        text = path.read_text(encoding="utf-8")
        for label, pattern in FORBIDDEN_PUBLIC_PATTERNS.items():
            if pattern.search(text):
                findings.append(f"{path.relative_to(ROOT)}: {label}")

    assert not findings, "Public-release values found:\n" + "\n".join(findings)
