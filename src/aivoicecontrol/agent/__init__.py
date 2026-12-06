"""Voice commands: a language model calling tools exposed by MCP servers.

Usage::

    async with open_agent(config) as agent:
        result = await agent.run("ouvre le projet AIVoiceControl")
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from aivoicecontrol.agent.agent import Action, Agent, AgentResult, ConfirmCallback
from aivoicecontrol.agent.conversation import Conversation
from aivoicecontrol.agent.journal import ActionJournal, account, read_journal
from aivoicecontrol.agent.llm import LlmClient, LlmError
from aivoicecontrol.agent.permissions import Policy
from aivoicecontrol.agent.settings_tools import Controls, build_server, write_desktop_settings
from aivoicecontrol.agent.tools import ServerSpec, ToolHub, server_specs
from aivoicecontrol.config import Config, resolve_llm_api_key

__all__ = [
    "Action",
    "ActionJournal",
    "Agent",
    "AgentResult",
    "ConfirmCallback",
    "Conversation",
    "LlmError",
    "Policy",
    "account",
    "open_agent",
    "read_journal",
]


def create_llm(config: Config) -> LlmClient:
    llm = config.llm
    try:
        key = resolve_llm_api_key(llm)
    except OSError as exc:
        raise LlmError(f"Cannot read the LLM API key file: {exc}") from exc
    return LlmClient(base_url=llm.api_base_url, api_key=key, models=llm.models, timeout_s=llm.timeout_s)


@asynccontextmanager
async def open_agent(
    config: Config, *, confirm: ConfirmCallback | None = None, controls: Controls | None = None
) -> AsyncIterator[Agent]:
    """Start the tool servers and connect to the language model, for one or more requests.

    ``confirm`` asks the user about calls needing a confirmation (refused without it).
    ``controls``: the running service, whose settings can then be changed by voice.
    """
    llm = create_llm(config)
    folder = Path(tempfile.mkdtemp(prefix="aivc-"))
    try:
        desktop_file = folder / "desktop.json"  # the servers read it at each call
        write_desktop_settings(config, desktop_file)
        env = {
            "AIVC_DESKTOP": json.dumps(dataclasses.asdict(config.desktop)),
            "AIVC_DESKTOP_FILE": str(desktop_file),
        }
        specs = server_specs(config.mcp, env)
        if controls is not None:
            specs.append(ServerSpec("assistant", "", instance=build_server(controls, llm, desktop_file)))
        async with ToolHub(specs, call_timeout_s=config.mcp.call_timeout_s) as hub:
            yield Agent(
                llm,
                hub,
                policy=Policy(config.permissions),
                confirm=confirm,
                journal=ActionJournal(),
                max_turns=config.llm.max_turns,
                conversation=Conversation(config.llm.context_exchanges, config.llm.context_minutes * 60),
            )
    finally:
        await llm.aclose()
        shutil.rmtree(folder, ignore_errors=True)
