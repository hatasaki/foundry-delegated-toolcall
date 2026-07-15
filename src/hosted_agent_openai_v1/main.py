"""Hosted Agent using a cross-account Azure OpenAI v1 model endpoint."""

from __future__ import annotations

import asyncio
import os
from urllib.parse import urlparse

from agent_framework import Agent
from agent_framework.openai import OpenAIChatClient
from agent_framework_foundry_hosting import FoundryToolbox, ResponsesHostServer
from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from dotenv import load_dotenv

load_dotenv()


def _openai_v1_endpoint() -> str:
    endpoint = os.environ["OPENAI_V1_MODEL_ENDPOINT"].strip()
    parsed = urlparse(endpoint)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not parsed.path.rstrip("/").endswith("/openai/v1")
    ):
        raise ValueError(
            "OPENAI_V1_MODEL_ENDPOINT must be an HTTPS URL ending in /openai/v1/"
        )
    return endpoint.rstrip("/") + "/"


async def main() -> None:
    credential = DefaultAzureCredential()
    model_token_provider = get_bearer_token_provider(
        credential,
        "https://ai.azure.com/.default",
    )

    # The hosted agent identity authenticates independently to two services:
    # the Toolbox in the hosting project and the model in the target account.
    toolbox = FoundryToolbox(credential)
    client = OpenAIChatClient(
        model=os.environ["OPENAI_V1_MODEL_DEPLOYMENT_NAME"],
        base_url=_openai_v1_endpoint(),
        credential=model_token_provider,
    )
    agent = Agent(
        client=client,
        instructions=(
            "You are an enterprise assistant. Use the available tools when useful. "
            "The model is served by an Azure OpenAI v1 endpoint in a separate "
            "Foundry account. Foundry runs MCP tools with per-user custom OAuth "
            "credentials after consent. Never claim that a tool ran when model, "
            "consent, or authorization failed."
        ),
        tools=toolbox,
        default_options={"store": False},
    )
    await ResponsesHostServer(agent).run_async()


if __name__ == "__main__":
    asyncio.run(main())
