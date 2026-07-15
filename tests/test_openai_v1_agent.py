from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_SOURCE = ROOT / "src" / "hosted_agent_openai_v1" / "main.py"


def test_openai_v1_agent_uses_direct_model_endpoint() -> None:
    source = AGENT_SOURCE.read_text(encoding="utf-8")
    ast.parse(source)

    assert "OpenAIChatClient" in source
    assert 'base_url=_openai_v1_endpoint()' in source
    assert "get_bearer_token_provider" in source
    assert '"https://ai.azure.com/.default"' in source
    assert 'credential=model_token_provider' in source
    assert "FoundryToolbox" in source
    assert "ResponsesHostServer" in source
    assert "FoundryChatClient" not in source
    assert "FOUNDRY_PROJECT_ENDPOINT" not in source
    assert '.endswith("/openai/v1")' in source