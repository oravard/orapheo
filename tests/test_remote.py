"""Tool servers reached at an address (agent/remote.py): an application's own server, joined
when it runs, its tools offered from what it listed before when it does not, joined again after
the application was closed and opened again; its token sent; never the assistant's task hit
when it goes away."""

import asyncio
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from orapheo.agent import remote
from orapheo.agent.tools import ServerSpec, ToolHub, spec_from_entry
from orapheo.agent.trust import NEW, TrustStore

SERVER = str(Path(__file__).with_name("mcp_test_server.py"))
TOKEN = "jeton-d-essai"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class App:
    """The application running the server: opened, closed, opened again."""

    def __init__(self, port):
        self.port, self.process = port, None

    def open(self):
        self.process = subprocess.Popen(
            [sys.executable, SERVER, "--http", str(self.port), TOKEN],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.1).close()
                return
            except OSError:
                time.sleep(0.05)
        raise AssertionError("test server not started")

    def close(self):
        if self.process is not None:
            self.process.terminate()
            self.process.wait(10)
            self.process = None


@pytest.fixture
def app():
    running = App(free_port())
    yield running
    running.close()


def spec_for(app, token=TOKEN, **kw):
    return ServerSpec(
        "calculette",
        "",
        url=f"http://127.0.0.1:{app.port}/mcp",
        headers={"Authorization": f"Bearer {token}"},
        **kw,
    )


def test_its_tools_offered_and_called_with_its_token(app):
    app.open()

    async def main():
        async with ToolHub([spec_for(app, only_tools=["add", "wipe"])]) as hub:
            names = sorted(t.name for t in hub.tools)
            added = await hub.call("add", {"a": 2, "b": 3})
            return names, added, hub.get("add").read_only

    names, added, safe = asyncio.run(main())
    assert names == ["add", "wipe"]
    assert (added.text, added.is_error, safe) == ("5", False, True)


def test_a_wrong_token_is_said(app):
    app.open()

    async def main():
        async with ToolHub([spec_for(app, token="autre")]) as hub:
            return [t.name for t in hub.tools]

    assert asyncio.run(main()) == []  # never listed: nothing to offer


def test_the_application_closed_at_start_then_opened(app):
    """Offered from what it listed before; joined at the first call once it runs."""
    spec = spec_for(app, only_tools=["add"])
    app.open()

    async def first():
        async with ToolHub([spec]) as hub:
            return [t.name for t in hub.tools]

    assert asyncio.run(first()) == ["add"]  # listed, kept
    app.close()

    async def later():
        async with ToolHub([spec]) as hub:
            names = [t.name for t in hub.tools]
            closed = await hub.call("add", {"a": 1, "b": 1})
            app.open()
            opened = await hub.call("add", {"a": 1, "b": 1})
            return names, closed, opened

    names, closed, opened = asyncio.run(later())
    assert names == ["add"]
    assert closed.is_error and "ne répond pas" in closed.text and "pas ouverte" in closed.text
    assert (opened.text, opened.is_error) == ("2", False)


def test_closed_and_opened_again_while_the_assistant_runs(app):
    """The connection lost: the assistant goes on; the next call joins the server again."""
    app.open()

    async def main():
        async with ToolHub([spec_for(app)]) as hub:
            before = await hub.call("add", {"a": 1, "b": 2})
            app.close()
            gone = await hub.call("add", {"a": 1, "b": 2})
            alive = await asyncio.sleep(0, "toujours là")  # the assistant's task not cancelled
            app.open()
            back = await hub.call("add", {"a": 2, "b": 2})
            again = await hub.call("add", {"a": 3, "b": 2})
            return before, gone, alive, back, again

    before, gone, alive, back, again = asyncio.run(main())
    assert before.text == "3" and alive == "toujours là"
    assert gone.is_error and "pas ouverte" in gone.text
    assert (back.text, back.is_error, again.text) == ("4", False, "5")


def test_opened_again_between_two_calls(app):
    """A session the server no longer knows: joined again and called, done once."""
    app.open()

    async def main():
        async with ToolHub([spec_for(app)]) as hub:
            first = await hub.call("add", {"a": 1, "b": 2})
            app.close()
            app.open()
            second = await hub.call("make", {"path": "~/b.odt"})
            return first, second

    first, second = asyncio.run(main())
    assert first.text == "3"
    assert (second.is_error, second.text) == (False, "Copié : ~/a.odt → ~/b.odt")


def test_tools_appearing_once_a_document_is_open_offered(app):
    """Nelson lists Writer's tools only once a Writer document is in front."""
    app.open()

    async def main():
        async with ToolHub([spec_for(app)]) as hub:
            before = hub.get("read_text")
            await hub.call("open_document", {"path": "/tmp/a.odt"})
            read = await hub.call("read_text", {})
            return before, read

    before, read = asyncio.run(main())
    assert before is None and (read.text, read.is_error) == ("Texte du document", False)


def test_never_answered_and_nothing_known_not_offered(app):
    async def main():
        async with ToolHub([spec_for(app)]) as hub:
            return hub.tools, hub.on_demand

    assert asyncio.run(main()) == ([], {})


def test_listings_merged_a_tool_absent_for_a_while_kept(tmp_path):
    """Nelson lists only the tools of the document in front: Writer's, then Calc's."""
    spec = ServerSpec("nelson", "", url="http://localhost:8766/mcp")
    writer = remote.Listed("text_read", "Lire", {"type": "object"})
    calc = remote.Listed("calc_read_range", "Lire des cellules", {"type": "object"})
    remote.remember(spec, [writer], "Consignes", tmp_path)
    tools, instructions = remote.remember(spec, [calc], "", tmp_path)
    assert sorted(t.name for t in tools) == ["calc_read_range", "text_read"]
    assert instructions == remote.cached(spec, tmp_path)[1] == "Consignes"  # kept
    moved = ServerSpec("nelson", "", url="http://localhost:8799/mcp")
    assert remote.cached(moved, tmp_path) is None  # another address: another server


def test_tools_tried_complete_those_listed_before(tmp_path):
    """A server listing only the tools of the document in front: the tools shipped as tried
    (Calc's) offered too, after Writer's were listed; what it really said wins."""
    tried = tmp_path / "tried.json"
    tried.write_text(
        '{"instructions": "", "tools": {"calc_read_range": {"description": "Lire des cellules"}, '
        '"text_read": {"description": "Tel qu\'essayé"}}}',
        encoding="utf-8",
    )
    spec = ServerSpec("nelson", "", url="http://localhost:8766/mcp", known_tools=tried)
    remote.remember(spec, [remote.Listed("text_read", "Lire", {"type": "object"})], "Consignes", tmp_path)
    tools, instructions = remote.cached(spec, tmp_path)
    assert sorted((t.name, t.description) for t in tools) == [
        ("calc_read_range", "Lire des cellules"),
        ("text_read", "Lire"),
    ]
    assert instructions == "Consignes"
    assert [t.name for t in remote.shipped(spec)] == ["calc_read_range", "text_read"]


def test_a_server_the_user_added_trusted_by_its_address(app, tmp_path):
    app.open()
    entry = {
        "name": "calculette",
        "url": f"http://127.0.0.1:{app.port}/mcp",
        "headers": {"Authorization": f"Bearer {TOKEN}"},
        "tools": ["add"],
    }
    spec = spec_from_entry(entry)
    assert (spec.command, spec.url, spec.needs_trust, spec.outside) == ("", entry["url"], True, True)
    store = TrustStore(tmp_path / "trusted.json")

    async def main():
        async with ToolHub([spec], trust=store) as hub:
            return [t.name for t in hub.tools], dict(hub.awaiting)

    assert asyncio.run(main()) == ([], {"calculette": NEW})  # never joined before the approval
    store.approve(spec)
    assert asyncio.run(main()) == (["add"], {})
    assert TOKEN not in (tmp_path / "trusted.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "url, ok",
    [
        ("http://localhost:8766/mcp", True),
        ("http://127.0.0.1:8766/mcp", True),
        ("http://[::1]:8766/mcp", True),
        ("https://exemple.org/mcp", True),
        ("http://192.168.1.10:8766/mcp", False),  # a token in clear on the network
        ("ftp://localhost/mcp", False),
        ("localhost:8766", False),
    ],
)
def test_addresses_taken(url, ok):
    assert (remote.url_problem(url) == "") is ok


def test_offered_as_tried_before_ever_joined(app, tmp_path):
    """Its application closed at the assistant's first start: the tools it lists as tried
    (shipped) offered; called once it runs, and what it really lists kept."""
    tried = tmp_path / "tried.json"
    tried.write_text(
        '{"instructions": "Consignes", "tools": {"add": {"description": "Ajouter", "input_schema": '
        '{"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}}}}',
        encoding="utf-8",
    )
    spec = spec_for(app, only_tools=["add"], known_tools=tried)

    async def main():
        async with ToolHub([spec]) as hub:
            offered = [(t.name, t.description) for t in hub.tools]
            closed = await hub.call("add", {"a": 1, "b": 1})
            app.open()
            opened = await hub.call("add", {"a": 1, "b": 1})
            return offered, hub.instructions.get("calculette"), closed, opened

    offered, instructions, closed, opened = asyncio.run(main())
    assert offered == [("add", "Ajouter")] and instructions == "Consignes"
    assert closed.is_error and "pas ouverte" in closed.text
    assert (opened.text, opened.is_error) == ("2", False)
    assert remote.cached(spec)[0][0].description != "Ajouter"  # what it really says, kept


def test_its_application_just_started_waited_for(app, tmp_path):
    """The model started the application (LibreOffice: its server listens a few seconds
    later): the call waits for it rather than saying it is not open."""
    import threading

    tried = tmp_path / "tried.json"
    tried.write_text('{"tools": {"add": {"description": "Ajouter", "input_schema": {}}}}', encoding="utf-8")
    spec = spec_for(app, known_tools=tried, starting=lambda: True)

    async def main():
        async with ToolHub([spec]) as hub:
            threading.Timer(1.0, app.open).start()
            return await hub.call("add", {"a": 2, "b": 5})

    added = asyncio.run(main())
    assert (added.text, added.is_error) == ("7", False)


def test_the_programs_it_starts_never_get_its_python_environment(monkeypatch):
    """LibreOffice started with the assistant's ``.venv/bin`` first in PATH (``uv run``):
    Nelson's server never listens."""
    import os

    from orapheo.mcp_servers._common import without_own_python

    scripts = os.path.dirname(sys.executable)
    env = {"PATH": os.pathsep.join([scripts, "/usr/bin"]), "VIRTUAL_ENV": sys.prefix, "LANG": "fr_FR.UTF-8"}
    cleaned = without_own_python(dict(env))
    if sys.prefix == sys.base_prefix:  # not in a virtual environment: nothing to take away
        assert cleaned == env
    else:
        assert cleaned == {"PATH": "/usr/bin", "LANG": "fr_FR.UTF-8"}


def test_an_editor_window_running_a_former_extension_is_not_a_change_to_approve(app, tmp_path):
    """The editor's address goes to the window in front: one started before its extension was
    updated answers with the former one (18 December 2026: 0.1.0 in front, 0.1.2 installed;
    each change of window asked the user to approve its tools again). Its tools are neither
    offered as they are nor taken for a change: that window is to be reloaded."""
    from types import SimpleNamespace

    tried = tmp_path / "tried.json"
    tried.write_text('{"tools": {"add": {"description": "Ajouter", "input_schema": {}}}}', encoding="utf-8")
    spec = spec_from_entry(
        {
            "name": "calculette",
            "url": f"http://127.0.0.1:{app.port}/mcp",
            "headers": {"Authorization": f"Bearer {TOKEN}"},
        }
    )
    spec.known_tools, spec.server_version, spec.outdated = (
        tried,
        "0.1.2",
        "ancienne {found}, la {wanted} installée",
    )
    store = TrustStore(tmp_path / "trusted.json")
    store.approve(spec)
    app.open()

    async def main():
        async with ToolHub([spec], trust=store) as hub:
            offered = [t.name for t in hub.tools]
            called = await hub.call("add", {"a": 1, "b": 1})
            return offered, called, dict(hub.awaiting)

    offered, called, awaiting = asyncio.run(main())
    assert offered == ["add"]  # as listed before, until the window in front answers
    assert called.is_error and "ancienne" in called.text and "la 0.1.2 installée" in called.text
    assert awaiting == {} and "pending" not in store.record("calculette")  # nothing to approve again
    assert remote.cached(spec)[0][0].description == "Ajouter"  # its former tools not kept
    current = SimpleNamespace(server_info=SimpleNamespace(version="0.1.2"))
    assert ToolHub._outdated(spec, current) == ""


def test_peeked_only_when_it_answers_at_once(app, tmp_path):
    """The assistant's own call before a turn (the documents open in LibreOffice): its
    application closed, or just starting, is neither waited for nor started."""
    tried = tmp_path / "tried.json"
    tried.write_text('{"tools": {"add": {"description": "Ajouter"}}}', encoding="utf-8")
    spec = spec_for(app, only_tools=["add"], known_tools=tried, starting=lambda: True)

    async def main():
        async with ToolHub([spec]) as hub:
            t = time.perf_counter()
            closed = await hub.peek("calculette", "add", {"a": 1, "b": 1})
            waited = time.perf_counter() - t
            app.open()
            return closed, waited, await hub.peek("calculette", "add", {"a": 1, "b": 1})

    closed, waited, opened = asyncio.run(main())
    assert closed is None and waited < 1.5
    assert opened == "2"
