"""AgentRunner: the agent kept open on its own thread, with a fake agent."""

import asyncio
import concurrent.futures
import contextlib
import queue
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from aivoicecontrol.agent.agent import Action, AgentResult
from aivoicecontrol.agent.llm import LlmError
from aivoicecontrol.agent.runner import AgentRunner
from aivoicecontrol.agent.tools import Tool
from aivoicecontrol.config import Config

TRASH = Tool("trash_path", "Corbeille", {}, "files")


class FakeAgent:
    def __init__(self, confirm):
        self.confirm = confirm
        self.hub = SimpleNamespace(tools=[TRASH])
        self.threads = set()

    async def run(self, request, *, on_event, voice=None, commit=lambda: True, withdrawn=None, desktop=""):
        self.threads.add(threading.current_thread().name)
        self.desktop = desktop
        if request == "risky":
            action = Action("trash_path", {"path": "~/a.txt"}, model="m")
            on_event("tool", action)
            return AgentResult(request, answer=await self.confirm(action, TRASH))
        if request == "slow":
            await asyncio.sleep(60)
        return AgentResult(request, answer=f"ok {request}")


class Opener:
    def __init__(self, failures=0):
        self.failures = failures
        self.opened = self.closed = 0
        self.agent = None

    @asynccontextmanager
    async def __call__(self, config, *, confirm):
        if self.failures:
            self.failures -= 1
            raise LlmError("Cannot read the LLM API key file")
        self.opened += 1
        self.agent = FakeAgent(confirm)
        try:
            yield self.agent
        finally:
            self.closed += 1


def started(opener, **kw):
    runner = AgentRunner(Config(), opener=opener, **kw)
    runner.start()
    return runner


def ask(runner, request, timeout=5):
    results = queue.Queue()
    runner.submit(request, results.put)
    return results.get(timeout=timeout)


def test_requests_are_answered_in_order_on_the_agent_thread():
    opener = Opener()
    runner = started(opener)
    results = queue.Queue()
    for request in ("un", "deux", "trois"):
        runner.submit(request, results.put, desktop=f"fenêtre {request}")
    assert [results.get(timeout=5).answer for _ in range(3)] == ["ok un", "ok deux", "ok trois"]
    assert opener.agent.threads == {"agent"}
    assert opener.agent.desktop == "fenêtre trois"  # each request with its own window
    runner.stop()
    assert (opener.opened, opener.closed) == (1, 1)


def test_unavailable_agent_reports_and_retries():
    opener = Opener(failures=2)  # at start, then at the first request
    runner = started(opener)
    result = ask(runner, "un")
    assert result.error == "Commandes vocales indisponibles : Cannot read the LLM API key file"
    assert ask(runner, "deux").answer == "ok deux"  # opened at the second request
    runner.stop()


def test_confirmation_answered_by_the_interface():
    asked = []

    def confirm(request, action, tool):
        future = concurrent.futures.Future()
        asked.append((request, action.tool, tool.name))
        threading.Timer(0.05, future.set_result, ("session",)).start()
        return future

    events = []
    runner = started(Opener(), confirm=confirm, on_event=lambda kind, action: events.append(kind))
    assert ask(runner, "risky").answer == "session"
    assert asked == [("risky", "trash_path", "trash_path")] and events == ["tool"]
    runner.stop()


def test_unanswered_confirmation_is_refused_and_abandoned():
    futures = []

    def confirm(request, action, tool):
        futures.append(concurrent.futures.Future())
        return futures[-1]

    runner = started(Opener(), confirm=confirm, confirm_timeout_s=0.1)
    assert ask(runner, "risky").answer == "no"
    assert futures[0].cancelled()  # the interface closes its question
    runner.stop()


def test_without_confirmation_risky_calls_are_refused():
    runner = started(Opener())
    assert ask(runner, "risky").answer == "no"
    runner.stop()


def test_stop_during_a_request_is_quick_and_closes_the_servers():
    opener = Opener()
    runner = started(opener)
    runner.submit("slow", lambda result: None)
    deadline = time.monotonic() + 5
    while not runner.busy and time.monotonic() < deadline:
        time.sleep(0.01)
    t = time.monotonic()
    runner.stop()
    assert time.monotonic() - t < 2 and opener.closed == 1


def test_submit_when_stopped():
    runner = AgentRunner(Config(), opener=Opener())
    assert "arrêtées" in ask(runner, "un").error  # never started
    runner.start()
    runner.stop()
    assert "arrêtées" in ask(runner, "un").error


class WithdrawableAgent(FakeAgent):
    async def run(self, request, *, on_event, voice=None, commit=lambda: True, withdrawn=None, desktop=""):
        if withdrawn is not None:  # the model takes its time; the user may go on speaking
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(withdrawn.wait(), 0.3)
        if not commit():
            from aivoicecontrol.agent.ticket import RequestWithdrawn

            raise RequestWithdrawn
        return AgentResult(request, answer=f"ok {request}")


def test_request_taken_back_is_never_answered():
    from aivoicecontrol.agent.ticket import Ticket

    opener = Opener()
    runner = started(opener)
    results = queue.Queue()
    runner.submit("prêt ?", results.put)
    assert results.get(timeout=5).answer == "ok prêt ?"
    opener.agent.__class__ = WithdrawableAgent
    early = Ticket()
    early.retract()  # taken back while waiting in the queue: never started
    runner.submit("ouvre Images", results.put, ticket=early)
    running = Ticket()
    runner.submit("ouvre le dossier Images", results.put, ticket=running)
    time.sleep(0.1)
    assert running.retract()  # while the model thinks
    runner.submit("ouvre le dossier Images, non, Vidéos", results.put, ticket=Ticket())
    late = results.get(timeout=5)
    assert late.answer == "ok ouvre le dossier Images, non, Vidéos"
    with pytest.raises(queue.Empty):
        results.get(timeout=0.2)
    runner.stop()


class CancellableAgent(FakeAgent):
    """« slow »: waits for the model until stopped; « risky »: asks a question first."""

    async def run(self, request, *, on_event, voice=None, commit=lambda: True, withdrawn=None, desktop=""):
        from aivoicecontrol.agent.ticket import RequestWithdrawn

        if request == "risky":
            action = Action("trash_path", {"path": "~/a.txt"}, model="m")
            await self.confirm(action, TRASH)
        elif request == "slow":
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(withdrawn.wait(), 30)
        if not commit():
            raise RequestWithdrawn(AgentResult(request, voice=voice))
        return AgentResult(request, answer=f"ok {request}")


def test_cancel_stops_the_request_under_way_and_those_waiting():
    opener = Opener()
    runner = started(opener)
    assert ask(runner, "prêt ?").answer == "ok prêt ?"
    opener.agent.__class__ = CancellableAgent
    results = queue.Queue()
    runner.submit("slow", results.put)
    runner.submit("suivante", results.put)
    assert wait_until(lambda: runner.busy) and runner.pending == 2
    assert runner.cancel() == 2
    first, second = results.get(timeout=2), results.get(timeout=2)
    assert (first.request, first.cancelled, second.request, second.cancelled) == (
        "slow",
        True,
        "suivante",
        True,
    )
    assert runner.pending == 0 and runner.cancel() == 0
    assert ask(runner, "après").answer == "ok après"  # the runner goes on
    runner.stop()


def test_cancel_withdraws_the_question_asked():
    futures = []

    def confirm(request, action, tool):
        futures.append(concurrent.futures.Future())
        return futures[-1]

    opener = Opener()
    runner = started(opener, confirm=confirm)
    assert ask(runner, "prêt ?").answer == "ok prêt ?"
    opener.agent.__class__ = CancellableAgent
    results = queue.Queue()
    runner.submit("risky", results.put)
    assert wait_until(lambda: futures)
    runner.cancel()
    assert futures[0].cancelled()  # the interface closes its dialog
    assert results.get(timeout=2).cancelled
    runner.stop()


def wait_until(condition, timeout=3):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_requests_are_all_cancelled_before_the_one_under_way_is_told():
    from aivoicecontrol.agent.ticket import Ticket

    under_way, waiting = Ticket(), Ticket()
    seen = []
    under_way.on_stop(lambda: seen.append(waiting.cancelled))  # the loop would start the next one
    assert Ticket.cancel_all([under_way, waiting]) == 2
    assert seen == [True]
    assert Ticket.cancel_all([under_way, waiting]) == 0 and not Ticket().retracted
