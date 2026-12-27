"""The frame around the window the assistant works in: which window (desktop/indicator.py), the
program drawing it (desktop/overlay.py --frame), what the runner tells it."""

import concurrent.futures
import inspect
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from orapheo.agent.agent import Action
from orapheo.agent.runner import AgentRunner
from orapheo.agent.tools import ServerSpec
from orapheo.catalog import MAIL_WORDS
from orapheo.config import Config
from orapheo.desktop import indicator, overlay, wayland
from orapheo.desktop.indicator import ACTING, ASKING, LOOKS, READING, Indicator, Target, matches, target_of
from orapheo.desktop.wayland import ACTIVATED, MINIMIZED, Screen, Window, WindowsUnavailable

NOTES = ("1", "Notes", "org.gnome.TextEditor")
PAGE = ("2", "Gmail — Mozilla Firefox", "org.mozilla.firefox")
QUESTION = ("9", "Orapheo — Confirmation", "orapheo")


def window(what, *states, frame=(10, 20, 600, 400)):
    return Window(*what, states=set(states), frame=frame)


def call(tool, server="desktop", **arguments):
    return Action(tool, arguments, server=server)


class Bench:
    """The indicator's own thread, played step by step; ``drawn``: the frame's label."""

    def __init__(self, *windows):
        self.windows = list(windows)
        self.it = it = Indicator(windows=lambda: self.windows)
        it._thread = SimpleNamespace(join=lambda timeout: None)  # its jobs are run here
        it._start = lambda: True
        it.begin()
        self.play()

    def play(self):
        self.it._step(0.001)

    def tool(self, action, spec=None, reads=False):
        self.it.event("tool", action, spec, reads=reads)
        self.play()

    def result(self, action, text="", ok=True):
        action.ok, action.result = ok, text
        self.it.event("result", action)
        self.play()

    @property
    def drawn(self):
        shown = self.it._shown
        return shown and next(kind for kind, (_, color) in LOOKS.items() if color == shown["color"])


# --- which window -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "target"),
    [
        (call("read_window"), Target("front")),
        (call("read_window", window="Firefox"), Target("named", ("Firefox",))),
        (call("act", element=3), Target("read")),
        (call("list_windows"), None),
        (call("get_clipboard"), None),
        (call("web_search", "web"), Target("browser")),
        (call("read_email", "mail"), Target("mail")),
        (call("find_contact", "mail"), None),
        (call("trash_path", "files"), None),
    ],
)
def test_the_window_a_tool_concerns(action, target):
    assert target_of(action) == target


def test_an_application_s_own_tools_concern_its_window():
    spec = ServerSpec("vscode", "x", keywords=["vscodium", "vs code", MAIL_WORDS[0]])
    target = target_of(call("editor_read", "vscode"), spec)
    assert matches(window(("1", "a.py - VSCodium", "com.visualstudio.CodeOSS")), target)
    assert not matches(window(("1", "VSCodium — Wikipédia", "org.mozilla.firefox")), target)
    assert not matches(window(("1", "Mail", "org.mozilla.Thunderbird")), target)


def test_named_window_browser_and_mail():
    assert matches(window(NOTES), Target("named", ("notes",)))
    assert not matches(window(NOTES), Target("named", ("Firefox",)))
    assert matches(window(PAGE), Target("browser")) and matches(window(PAGE), Target("mail"))
    assert not matches(window(NOTES), Target("browser"))


# --- the frame during a request ---------------------------------------------------------------


def test_read_then_act_in_the_window_in_front():
    bench = Bench(window(NOTES, ACTIVATED), window(PAGE))
    assert bench.drawn is None  # nothing done yet
    read = call("read_window")
    bench.tool(read, reads=True)
    assert bench.drawn == READING and bench.it._shown["box"] == [10, 20, 600, 400]
    bench.result(read, "Fenêtre « Notes » (gnome-text-editor) (au premier plan) :\n[1] …")
    bench.tool(call("act", element=1))
    assert bench.drawn == ACTING
    bench.windows[0].frame = (50, 60, 600, 400)
    bench.play()
    assert bench.it._shown["box"] == [50, 60, 600, 400]  # follows it
    bench.windows = [window(PAGE, ACTIVATED), window(NOTES)]  # the user went elsewhere
    bench.play()
    assert bench.drawn is None


def test_a_window_behind_another_is_not_framed():
    bench = Bench(window(PAGE, ACTIVATED), window(NOTES))
    read = call("read_window", window="Notes")
    bench.tool(read, reads=True)
    assert bench.drawn is None
    bench.result(read, "Fenêtre « Notes » (gnome-text-editor) :\n[1] …")
    bench.tool(call("act", element=1))
    assert bench.drawn is None  # acts behind: not in the page in front
    bench.windows = [window(NOTES, ACTIVATED), window(PAGE)]
    bench.play()
    assert bench.drawn == ACTING


def test_a_window_opened_by_an_action_is_framed_in_turn():
    bench = Bench(window(NOTES, ACTIVATED))
    act = call("press_keys", keys="ctrl+o")
    bench.tool(act)
    bench.windows = [window(("3", "Ouvrir", "org.gnome.TextEditor"), ACTIVATED), window(NOTES)]
    bench.play()
    assert bench.drawn is None
    bench.result(act, "Touches envoyées.\nNouvelle fenêtre au premier plan : « Ouvrir » (TextEditor).")
    assert bench.drawn == ACTING and bench.it._read == "3"


@pytest.mark.parametrize("at_once", [True, False])
def test_what_was_refused_is_not_said_done(at_once):
    bench = Bench(window(NOTES, ACTIVATED))
    read = call("read_window")
    drawn = []
    draw = bench.it._draw
    bench.it._draw = lambda state: (drawn.append(state), draw(state))
    if at_once:
        bench.it.event("tool", read, reads=True)
    else:
        bench.tool(read, reads=True)
    bench.result(read, "lecture de « Notes » interdite par la configuration", ok=False)
    assert bench.drawn is None and any(drawn) is not at_once


@pytest.mark.parametrize("seen_before", [True, False])
def test_the_question_shows_the_window_it_is_about(seen_before):
    bench = Bench(window(NOTES, ACTIVATED))
    action = call("press_keys", keys="ctrl+s")
    asking = [window(QUESTION, ACTIVATED, frame=(100, 200, 460, 200)), window(NOTES)]
    if seen_before:
        bench.tool(action)
        bench.it.asking(True)
        bench.windows = asking
    else:  # the question came before the windows were told (COSMIC)
        bench.windows = asking
        bench.it.event("tool", action)
        bench.it.asking(True)
    bench.play()
    assert bench.drawn == ASKING
    assert bench.it._shown["holes"] == [[100, 160, 460, 240]]  # the question is not drawn over
    bench.windows[1].states = {MINIMIZED}
    bench.play()
    assert bench.drawn is None
    bench.windows = [window(NOTES, ACTIVATED)]
    bench.it.asking(False)
    bench.play()
    assert bench.drawn == ACTING


def test_a_question_about_no_window_frames_none():
    bench = Bench(window(NOTES, ACTIVATED))
    read = call("read_window")
    bench.tool(read, reads=True)
    bench.result(read, "Fenêtre « Notes » (x) (au premier plan) :")
    bench.tool(call("trash_path", "files"))
    assert bench.drawn == READING
    bench.it.asking(True)
    bench.play()
    assert bench.drawn is None


def test_the_frame_goes_shortly_after_the_request(monkeypatch):
    bench = Bench(window(NOTES, ACTIVATED))
    bench.tool(call("type_text", text="a"))
    bench.it.end()
    bench.play()
    assert bench.drawn == ACTING  # time to be seen
    now = time.monotonic()
    monkeypatch.setattr(indicator.time, "monotonic", lambda: now + indicator.LINGER_S + 1)
    bench.play()
    assert bench.drawn is None and bench.it._work is None


def test_a_desktop_not_telling_its_windows():
    bench = Bench(window(NOTES, ACTIVATED, frame=None))
    bench.tool(call("type_text", text="a"))
    assert bench.drawn is None

    def unknown():
        raise WindowsUnavailable("none")

    bench.it._windows = unknown
    bench.tool(call("type_text", text="a"))
    assert bench.drawn is None


def test_the_answers_it_relies_on_are_the_tools_own():
    from orapheo.mcp_servers import desktop

    source = inspect.getsource(desktop)
    assert indicator.IN_FRONT in source and indicator.NEW_WINDOW in source
    assert all(callable(getattr(desktop, name)) for name in indicator.DESKTOP_TOOLS)


# --- the program drawing it -------------------------------------------------------------------

NOTED = """import sys
for line in sys.stdin:
    open(sys.argv[1], "a").write(line)
open(sys.argv[1], "a").write("closed")
"""


def test_the_program_is_told_and_stopped(tmp_path):
    seen = tmp_path / "seen"
    it = Indicator(windows=lambda: [window(NOTES, ACTIVATED)],
                   command=[sys.executable, "-c", NOTED, str(seen)])  # fmt: skip
    it.begin()
    it.event("tool", call("type_text", text="a"))
    it.stop()
    first, last = seen.read_text().splitlines()
    assert json.loads(first)["text"] == "Orapheo agit" and last == "closed"


def test_a_program_that_fails_is_given_up(caplog):
    it = Indicator(windows=lambda: [window(NOTES, ACTIVATED)],
                   command=[sys.executable, "-c", "import sys; sys.exit('no screen')"])  # fmt: skip
    for _ in range(indicator.MAX_FAILURES):
        assert it._start()
        it._process.wait(10)
    assert not it._start() and "no screen" in caplog.text


def test_disabled_nothing_starts():
    it = Indicator(lambda: False)
    it.begin()
    it.event("tool", call("type_text", text="a"))
    it.end()
    it.stop()
    assert it._thread is None and it._jobs.empty()
    assert os.environ.get(wayland.NO_DESKTOP_ENV) and indicator.create(lambda: True) is None


@pytest.mark.skipif(sys.platform != "linux", reason="Wayland")
def test_without_a_desktop_the_frame_s_program_says_so(tmp_path):
    env = {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-m", "orapheo.desktop.overlay", "--frame"], input="", env=env,
                          capture_output=True, text=True, timeout=30)  # fmt: skip
    assert done.returncode == 1 and "neither" in done.stderr


def test_the_frame_drawn():
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])  # the next tests' windows need this kind
    image = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    state = {"box": [120, 50, 300, 200], "text": "Orapheo agit", "color": "#c25100",
             "holes": [[200, 40, 50, 30]]}  # fmt: skip
    overlay.paint_frame(painter, state, Screen(100, 0, 400, 300))
    painter.end()
    assert QColor(image.pixel(22, 150)).name() == "#c25100"  # the left edge, from this screen's corner
    assert image.pixelColor(170, 150).alpha() == 0  # the content is not covered
    assert image.pixelColor(120, 52).alpha() == 0 and image.pixelColor(200, 52).alpha() == 255  # the hole
    assert QColor(image.pixel(170, 229)).name() == "#c25100"  # the label, above its text
    assert app is not None


# --- what the runner tells it -----------------------------------------------------------------


def test_the_runner_tells_each_step():
    from test_runner import Opener, ask

    told = []

    class Told:
        def __getattr__(self, name):
            return lambda *a, **k: told.append((name, *(getattr(x, "tool", x) for x in a), *k.values()))

    def confirm(request, action, tool):
        future = concurrent.futures.Future()
        future.set_result("yes")
        return future

    runner = AgentRunner(Config(), opener=Opener(), confirm=confirm, indicator=Told())
    runner.start()
    assert ask(runner, "risky").answer == "yes"
    runner.stop()
    assert told == [
        ("begin",),
        ("event", "tool", "trash_path", None, False),
        ("asking", True),
        ("asking", False),
        ("end",),
        ("stop",),
    ]


def test_a_failing_indicator_fails_no_request():
    from test_runner import Opener, ask

    class Failing:
        def __getattr__(self, name):
            raise RuntimeError(name)

    runner = AgentRunner(Config(), opener=Opener(), indicator=Failing())
    runner.start()
    assert ask(runner, "un").answer == "ok un"
    runner.stop()
