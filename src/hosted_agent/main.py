"""Microsoft Agent Framework agent hosted by Microsoft Foundry."""

from __future__ import annotations

import asyncio
import os

from agent_framework import Agent
from agent_framework.foundry import FoundryChatClient
from agent_framework_foundry_hosting import FoundryToolbox, ResponsesHostServer
from azure.identity import DefaultAzureCredential
from dotenv import load_dotenv

load_dotenv()


async def main() -> None:
    credential = DefaultAzureCredential()

    # FoundryToolbox resolves TOOLBOX_ENDPOINT, authenticates with the hosted
    # agent identity, and forwards x-agent-foundry-call-id for delegated calls.
    toolbox = FoundryToolbox(credential)
    client = FoundryChatClient(
        project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        model=os.environ["AZURE_AI_MODEL_DEPLOYMENT_NAME"],
        credential=credential,
    )
    agent = Agent(
        client=client,
        instructions=(
            "You are an enterprise assistant. Use the available tools when useful. "
            "Foundry runs tools with per-user custom OAuth credentials after consent. "
            "Never claim that a tool ran when consent or authorization failed."
        ),
        tools=toolbox,
        default_options={"store": False},
    )
    server = ResponsesHostServer(agent)
    await server.run_async()


if __name__ == "__main__":
    asyncio.run(main())
