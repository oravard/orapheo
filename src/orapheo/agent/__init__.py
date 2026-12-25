"""Voice commands: a language model calling tools exposed by MCP servers.

Usage::

    async with open_agent(config) as agent:
        result = await agent.run("ouvre le projet Orapheo")
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from orapheo.agent import delegate, eu
from orapheo.agent.agent import Action, Agent, AgentResult, ConfirmCallback
from orapheo.agent.availability import hidden_tools
from orapheo.agent.conversation import Conversation
from orapheo.agent.journal import ActionJournal, account, read_journal
from orapheo.agent.llm import LlmClient, LlmError
from orapheo.agent.macros import MacroBook
from orapheo.agent.permissions import Policy
from orapheo.agent.quick import QuickPaths
from orapheo.agent.quick_book import QuickBook
from orapheo.agent.settings_tools import Controls, build_server, write_desktop_settings
from orapheo.agent.tidy import Desktop, Tidy
from orapheo.agent.tools import ServerSpec, ToolHub, server_specs
from orapheo.agent.trust import NOT_ADDED, TrustStore
from orapheo.catalog import catalog_specs, replaced_builtins
from orapheo.config import Config, resolve_llm_api_key
from orapheo.connectors import connector_specs
from orapheo.help import commands_for_model
from orapheo.i18n import get_rules

log = logging.getLogger(__name__)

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
    return LlmClient(
        base_url=llm.api_base_url,
        api_key=key,
        models=llm.models,
        timeout_s=llm.timeout_s,
        answer_timeout_s=llm.answer_timeout_s,
        eu=eu.EuLookup() if eu.applies(llm.api_base_url, llm.eu_servers) else None,
    )


def quick_paths(config: Config, desktop_file: Path) -> QuickPaths | None:
    """Requests done without the model (agent/quick.py), with the applications chosen for each
    usage as they are now (they can be changed by voice: written to ``desktop_file``), and the
    user's own quick commands (agent/quick_book.py)."""
    if not config.llm.quick_paths:
        return None

    def choices() -> dict[str, str]:
        try:
            apps = json.loads(desktop_file.read_text(encoding="utf-8")).get("apps")
        except (OSError, ValueError, AttributeError):
            apps = None
        return apps if isinstance(apps, dict) else dict(config.desktop.apps)

    return QuickPaths(get_rules(config.language), choices=choices, book=QuickBook())


@asynccontextmanager
async def open_agent(
    config: Config, *, confirm: ConfirmCallback | None = None, controls: Controls | None = None
) -> AsyncIterator[Agent]:
    """Start the tool servers and connect to the language model, for one or more requests.

    ``confirm`` asks the user about calls needing a confirmation (refused without it).
    ``controls``: the running service, whose settings can then be changed by voice, and which
    announces the scheduled tasks (agent/tasks.py): these exist only with it.
    """
    llm = create_llm(config)
    folder = Path(tempfile.mkdtemp(prefix="orapheo-"))
    try:
        desktop_file = folder / "desktop.json"  # the servers read it at each call
        write_desktop_settings(config, desktop_file)
        env = {
            "ORAPHEO_DESKTOP": json.dumps(dataclasses.asdict(config.desktop)),
            "ORAPHEO_DESKTOP_FILE": str(desktop_file),
            "ORAPHEO_LANGUAGE": config.language,  # the user's
            "ORAPHEO_CATALOG": ",".join(config.mcp.catalog),  # MailCraft opened with its channel
        }
        specs = server_specs(config.mcp, env)
        try:  # applications driven through their own tools, chosen in the settings
            specs += connector_specs(config)
        except Exception:  # never stops the assistant: it does without them
            log.exception("Connectors not set up")
        try:  # servers of other programs we tried (catalog.py), added or that could be
            specs += catalog_specs(config)
            if replaced := replaced_builtins(config):  # the mail application's own tools
                specs = [s for s in specs if s.name not in replaced or s.on_demand]
                log.info("Assistant's servers left out for an application's own tools: %s", replaced)
        except Exception:
            log.exception("Catalog servers not set up")
        scheduler = None
        if controls is not None:
            specs.append(ServerSpec("assistant", "", instance=build_server(controls, llm, desktop_file)))
            if hasattr(controls, "announce_task"):
                from orapheo.agent import tasks

                scheduler = tasks.Scheduler(
                    announce=controls.announce_task, submit=getattr(controls, "submit_task_request", None)
                )
                specs.append(ServerSpec(tasks.SERVER, "", instance=tasks.build_server(scheduler)))
        works = None
        if config.claude_code.enabled and hasattr(controls, "announce_task") and delegate.find_program():
            works = delegate.Works(
                announce=controls.announce_task, config=config.claude_code, language=config.language
            )
            specs.append(ServerSpec(delegate.SERVER, "", instance=delegate.build_server(works)))
        async with ToolHub(
            specs, call_timeout_s=config.mcp.call_timeout_s, hidden=hidden_tools(), trust=TrustStore()
        ) as hub:
            waiting = {name: why for name, why in hub.awaiting.items() if why != NOT_ADDED}
            if waiting and hasattr(controls, "servers_awaiting"):  # not those it could add
                controls.servers_awaiting(waiting)
            policy = Policy(config.permissions)
            agent = Agent(
                llm,
                hub,
                policy=policy,
                confirm=confirm,
                journal=ActionJournal(),
                max_turns=config.llm.max_turns,
                plan_max_turns=config.llm.plan_max_turns,
                conversation=Conversation(config.llm.context_exchanges, config.llm.context_minutes * 60),
                commands=commands_for_model(get_rules(config.language)),
                language=config.language,
                macros=MacroBook(),
                quick=quick_paths(config, desktop_file),
                tidy=Tidy(
                    Desktop(getattr(controls, "open_windows", None)),
                    enabled=lambda: getattr(controls, "config", config).desktop.tidy_up,
                ),
            )
            if scheduler is None:
                yield agent
                return

            def level(tool):  # the model in use when the task runs
                model = llm.models[0] if llm.models else ""
                return policy.level(model, tool.name, tool.server, tool.risky)

            scheduler.attach(hub, level, agent.journal, agent.conversation)
            agent.scheduler = scheduler
            if works is not None:
                works.journal, works.conversation = agent.journal, agent.conversation
                works.editor_state = lambda: hub.peek("vscode", "editor_state", {})
                agent.works = works
                works.opened()
            running = asyncio.create_task(scheduler.run(), name="scheduled-tasks")
            try:
                yield agent
            finally:
                if works is not None:
                    await works.close()
                running.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await running
    finally:
        await llm.aclose()
        shutil.rmtree(folder, ignore_errors=True)
