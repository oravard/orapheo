"""Voice commands in the background: one agent kept open on its own thread and event loop.

The tool servers start once (about half a second each), and approvals given "for the
session" last as long as the runner. Requests are handled one at a time, in order; the
caller is never blocked (dictation goes on while the model works).

Confirmations are asked through ``confirm``, called on the agent's thread: it must return at
once a :class:`concurrent.futures.Future` that the interface completes later with "yes",
"session" or "no". Without an answer in time, the call is refused and the future cancelled
(the interface then closes its question).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

from orapheo.agent.agent import Action, Agent, AgentResult, EventCallback
from orapheo.agent.ticket import RequestWithdrawn, Ticket
from orapheo.agent.tools import Tool, reads_only
from orapheo.config import Config

from orapheo.translations import tr

log = logging.getLogger(__name__)

# (request, action, tool) -> future answer: "yes", "session" or "no"
ConfirmRequest = Callable[[str, Action, Tool], "concurrent.futures.Future[str]"]
DoneCallback = Callable[[AgentResult], None]

CONFIRM_TIMEOUT_S = 120.0
STOP_TIMEOUT_S = 5.0


def _default_opener(config: Config, **kwargs: Any):
    from orapheo.agent import open_agent

    return open_agent(config, **kwargs)


class AgentRunner:
    def __init__(
        self,
        config: Config,
        *,
        confirm: ConfirmRequest | None = None,
        on_event: EventCallback | None = None,
        opener: Callable[..., Any] = _default_opener,
        confirm_timeout_s: float = CONFIRM_TIMEOUT_S,
        controls: Any = None,
        indicator: Any = None,
    ) -> None:
        self.config = config
        self.agent: Agent | None = None
        self.open_error = ""
        self._confirm = confirm
        self._on_event = on_event
        self._opener = opener
        self._controls = controls  # the service: its settings can be changed by voice
        self._indicator = indicator  # shows the window worked in (desktop/indicator.py)
        self.confirm_timeout_s = confirm_timeout_s
        self._loop = asyncio.new_event_loop()
        self._queue: asyncio.Queue[tuple[str, DoneCallback, dict | None, Ticket, str] | None] | None = None
        self._ready = threading.Event()  # the queue exists: requests can be submitted
        self._thread: threading.Thread | None = None
        self._main_task: asyncio.Task[None] | None = None
        self._request = ""  # request being handled (shown with confirmations)
        self.busy = False
        self._tickets: set[Ticket] = set()  # requests queued or being handled
        self._tickets_lock = threading.Lock()
        self._confirmation: concurrent.futures.Future[str] | None = None  # question being asked

    # --- lifecycle -----------------------------------------------------------------------

    def start(self) -> None:
        """Start the thread; the agent (tool servers) opens in the background."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run_loop, name="agent", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Stop after closing the tool servers; a request in progress is abandoned."""
        if self._thread is None:
            return
        if self._ready.wait(STOP_TIMEOUT_S) and not self._loop.is_closed():
            try:
                if self.busy and self._main_task is not None:
                    self._loop.call_soon_threadsafe(self._main_task.cancel)
                else:
                    self._loop.call_soon_threadsafe(self._queue.put_nowait, None)
            except RuntimeError:  # loop already closed
                pass
        self._thread.join(STOP_TIMEOUT_S)
        if self._thread.is_alive():
            log.warning("Agent thread did not stop in time")
        self._thread = None
        self._indicate("stop")

    def submit(
        self,
        request: str,
        done: DoneCallback,
        *,
        voice: dict | None = None,
        ticket: Ticket | None = None,
        desktop: str = "",
    ) -> None:
        """Queue a request; ``done`` is called with its result, on the agent's thread.
        ``voice``: how the request was heard (recorded in the journal). ``desktop``: the window
        in front when it was said, for the model (desktop/context.py). ``ticket``: the request
        may be taken back before it has any effect; ``done`` is then never called. A cancelled
        request (cancel()) is answered with ``cancelled`` set."""
        if self._thread is None or not self._ready.wait(STOP_TIMEOUT_S) or self._loop.is_closed():
            done(AgentResult(request, error=tr("Commandes vocales arrêtées."), voice=voice))
            return
        ticket = ticket or Ticket()
        with self._tickets_lock:
            self._tickets.add(ticket)
        self._loop.call_soon_threadsafe(self._queue.put_nowait, (request, done, voice, ticket, desktop))

    @property
    def pending(self) -> int:
        """Requests queued or being handled."""
        with self._tickets_lock:
            return sum(not t.stopped for t in self._tickets)

    def cancel(self) -> int:
        """« Laisse tomber »: stop every request queued or under way (any thread). The model's
        reply is not waited for, no further tool is called, a question asked is withdrawn;
        what is done is not undone. Returns the number of requests cancelled."""
        with self._tickets_lock:
            tickets = list(self._tickets)
        cancelled = Ticket.cancel_all(tickets)
        confirmation = self._confirmation
        if cancelled and confirmation is not None:
            confirmation.cancel()  # the interface closes the question
        return cancelled

    def forget(self) -> None:
        """Start a new conversation: the next request is understood on its own."""
        if self.agent is not None:
            self.agent.conversation.clear()

    # --- agent thread --------------------------------------------------------------------

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("Agent thread failed")
        finally:
            self._loop.close()

    async def _main(self) -> None:
        self._main_task = asyncio.current_task()
        self._queue = asyncio.Queue()
        self._ready.set()
        async with AsyncExitStack() as stack:
            await self._open(stack)
            while (job := await self._queue.get()) is not None:
                request, done, voice, ticket, desktop = job
                self.busy, self._request = True, request
                try:
                    if ticket.stopped:  # before it started
                        result = self._stopped(ticket, request, voice)
                    else:
                        self._indicate("begin")
                        result = await self._handle(stack, request, voice, ticket, desktop)
                finally:
                    self._indicate("end")
                    self.busy = False
                    with self._tickets_lock:
                        self._tickets.discard(ticket)
                if result is None:  # taken back
                    log.info("Request taken back: « %s »", request)
                    continue
                if result.cancelled:
                    log.info("Request cancelled: « %s »", request)
                try:
                    done(result)
                except Exception:
                    log.exception("Voice command callback failed")

    async def _open(self, stack: AsyncExitStack) -> None:
        """Open the agent within the main task (MCP connections must close in the task that
        opened them). A failure is kept and retried with the next request."""
        try:
            extra = {"controls": self._controls} if self._controls is not None else {}
            self.agent = await stack.enter_async_context(
                self._opener(self.config, confirm=self._ask, **extra)
            )
            self.open_error = ""
            tools = ", ".join(t.name for t in self.agent.hub.tools) or "aucun"
            log.info("Voice commands ready, tools: %s", tools)
        except Exception as exc:
            log.warning("Voice commands unavailable: %s", exc)
            self.open_error = str(exc) or type(exc).__name__

    async def _handle(
        self, stack: AsyncExitStack, request: str, voice: dict | None, ticket: Ticket, desktop: str = ""
    ) -> AgentResult | None:
        """The result; None if taken back; ``cancelled`` set if cancelled."""
        if self.agent is None:
            await self._open(stack)
        if self.agent is None:
            if not ticket.commit():
                return self._stopped(ticket, request, voice)
            error = f"Commandes vocales indisponibles : {self.open_error}"
            return AgentResult(request, error=error, voice=voice)
        withdrawn = asyncio.Event()
        ticket.on_stop(lambda: self._loop.call_soon_threadsafe(withdrawn.set))
        try:
            return await self.agent.run(
                request,
                on_event=self._event,
                voice=voice,
                commit=ticket.commit,
                withdrawn=withdrawn,
                desktop=desktop,
            )
        except RequestWithdrawn as exc:
            return self._stopped(ticket, request, voice, exc.args[0] if exc.args else None)
        except Exception as exc:  # the agent itself reports model failures in the result
            log.exception("Voice command failed")
            if not ticket.commit():
                return self._stopped(ticket, request, voice)
            return AgentResult(request, error=repr(exc), voice=voice)

    @staticmethod
    def _stopped(
        ticket: Ticket, request: str, voice: dict | None, partial: AgentResult | None = None
    ) -> AgentResult | None:
        if not ticket.cancelled:  # taken back: nothing to answer
            return None
        result = partial or AgentResult(request, voice=voice)
        result.cancelled = True
        return result

    def _indicate(self, what: str, *args: Any, **kwargs: Any) -> None:
        """Tell the indicator, which never waits and never makes a request fail."""
        if self._indicator is not None:
            try:
                getattr(self._indicator, what)(*args, **kwargs)
            except Exception:
                log.exception("Window indicator failed")

    def _indicate_action(self, kind: str, action: Action) -> None:
        if self._indicator is None or self.agent is None:
            return
        hub = self.agent.hub
        spec = next((s for s in getattr(hub, "specs", []) if s.name == action.server), None)
        tool = next((t for t in hub.tools if t.name == action.tool), None)
        reads = tool is not None and (
            tool.read_only
            or (spec is not None and reads_only(spec, hub.server_name(tool.name), action.arguments))
        )
        application = spec if spec is not None and spec.outside else None
        self._indicate("event", kind, action, application, reads=reads)

    def _event(self, kind: str, action: Action) -> None:
        self._indicate_action(kind, action)
        if self._on_event is not None:
            try:
                self._on_event(kind, action)
            except Exception:
                log.exception("Agent event callback failed")

    async def _ask(self, action: Action, tool: Tool) -> str:
        if self._confirm is None:
            return "no"
        self._indicate("asking", True)
        try:
            return await self._answer(action, tool)
        finally:
            self._indicate("asking", False)

    async def _answer(self, action: Action, tool: Tool) -> str:
        future = self._confirm(self._request, action, tool)
        self._confirmation = future
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), self.confirm_timeout_s)
        except TimeoutError:
            log.info("No answer to the confirmation of %s: refused", action.tool)
            return "no"
        except asyncio.CancelledError:
            future.cancel()
            if future.cancelled() and not asyncio.current_task().cancelling():
                return "no"  # withdrawn by cancel(): the request stops right after
            raise
        finally:
            self._confirmation = None
