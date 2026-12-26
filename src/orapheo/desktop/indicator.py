"""Shows which window the assistant works in: a frame around it, with « Orapheo lit », « Orapheo
agit » or « Orapheo attend votre accord ».

During a request, each tool called tells the window it concerns, if any (``target_of``). The frame
is drawn over everything (desktop/overlay.py, another program), so only around the window in front:
on one behind another, it would seem to be about the wrong one. It follows that window, goes away
with it, and at the end of the request.

Everything runs on a thread of its own: an action never waits for the indicator, and nothing here
can make it fail. Linux only, on the desktops telling where the windows are.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from orapheo.desktop import wayland
from orapheo.desktop.wayland import Window, WindowsUnavailable
from orapheo.translations import N_, tr
from orapheo.userdirs import normalize

log = logging.getLogger(__name__)

READING, ACTING, ASKING = "read", "act", "ask"
LOOKS = {  # what is written, the colour (white is readable on each)
    READING: (N_("Orapheo lit"), "#1565c0"),
    ACTING: (N_("Orapheo agit"), "#c25100"),
    ASKING: (N_("Orapheo attend votre accord"), "#8e24aa"),
}

POLL_S = 0.4  # between two looks at the windows, during a request
BEAT_S = 4.0  # the drawing program is told again that the frame holds (overlay.SILENCE_S)
LINGER_S = 1.2  # an action is often shorter than the time to see the frame
IDLE_S = 300.0  # the drawing program kept ready between two requests
MAX_FAILURES = 2  # of the drawing program: then given up until the assistant restarts
TITLE_BAR = 40  # above the place KDE gives for a window

OWN_APP = "orapheo"
BROWSERS = ("firefox", "librewolf", "waterfox", "floorp", "zen", "chromium", "chrome", "brave", "vivaldi")

# Which window a tool concerns
FRONT = "front"  # the one in front when it is called
NAMED = "named"  # the one of that name (argument « window »)
READ = "read"  # the last one read by read_window (act)
BROWSER, MAIL, APP = "browser", "mail", "app"
DESKTOP_TOOLS = {
    "read_window": FRONT, "focus_window": FRONT, "press_keys": FRONT, "type_text": FRONT,
    "get_selection": FRONT, "replace_selection": FRONT, "click_number": FRONT, "act": READ,
}  # fmt: skip
MAIL_TOOLS = {"list_emails", "read_email", "compose_email", "send_email", "send_open_email", "reply_email"}
# What the desktop tools' answers say (mcp_servers/desktop.py)
IN_FRONT = "(au premier plan)"
NEW_WINDOW = "Nouvelle fenêtre au premier plan"
READ_TITLE = re.compile(r"enêtre « (.*?) »")


@dataclass(frozen=True)
class Target:
    place: str
    words: tuple[str, ...] = ()  # naming the window (NAMED) or its application (APP)


def target_of(action: Any, spec: Any = None) -> Target | None:
    """The window concerned by a tool call; None: none in particular (a file, a setting…).
    ``spec``: the application whose server it is (agent/tools.py), if one."""
    if action.server == "desktop":
        place = DESKTOP_TOOLS.get(action.tool)
        name = (action.arguments or {}).get("window")
        if place == FRONT and isinstance(name, str) and name.strip():
            return Target(NAMED, (name,))
        return Target(place) if place else None
    if action.server == "web":
        return Target(BROWSER)
    if action.server == "mail":
        return Target(MAIL) if action.tool in MAIL_TOOLS else None
    if spec is not None:
        from orapheo.catalog import MAIL_WORDS  # MailCraft's too: any mail application's title

        return Target(APP, (spec.name, *(word for word in spec.keywords if word not in MAIL_WORDS)))
    return None


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", normalize(text))


def is_browser(window: Window) -> bool:
    return any(name in normalize(window.app_id) for name in BROWSERS)


def is_own(window: Window) -> bool:
    return window.label.lower() == OWN_APP


def matches(window: Window, target: Target) -> bool:
    """The window in front is the one meant (FRONT and READ go by its identifier)."""
    if target.place == BROWSER:
        return is_browser(window)
    if target.place == MAIL:
        return "thunderbird" in normalize(window.app_id) or (
            is_browser(window) and "gmail" in normalize(window.title)
        )
    if target.place == NAMED:
        from orapheo.mcp_servers.apps import MIN_SCORE, score  # as the tools do

        name = target.words[0]
        close = max(score(name, window.label, window.app_id), 0.95 * score(name, window.title))
        return close >= MIN_SCORE or normalize(name) in normalize(f"{window.title} {window.app_id}")
    if target.place == APP:
        # a page about an application is not that application
        shown = window.app_id if is_browser(window) else f"{window.app_id} {window.title}"
        found = _compact(shown)
        return any(len(word) >= 4 and word in found for word in map(_compact, target.words))
    return False


@dataclass
class _Work:
    """What the assistant does, in which window."""

    target: Target
    kind: str
    window: str | None = None  # its identifier, once found


def _windows() -> list[Window]:
    return wayland.list_windows(placed=True)


class Indicator:
    """``enabled`` is asked at each request (the setting may change)."""

    def __init__(
        self,
        enabled: Callable[[], bool] = lambda: True,
        *,
        windows: Callable[[], list[Window]] = _windows,
        command: list[str] | None = None,
    ) -> None:
        self._enabled = enabled
        self._windows = windows
        self._command = command or [sys.executable, "-m", "orapheo.desktop.overlay", "--frame"]
        self._jobs: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        # below: the thread's own
        self._active = False  # a request is being handled
        self._work: _Work | None = None
        self._before: _Work | None = None  # until the action under way succeeds
        self._concerned = False  # the action under way concerns a window
        self._asking = False
        self._read: str | None = None  # the window last read: « act » acts in it
        self._front: str | None = None  # last seen in front, the assistant's own left out
        self._until = 0.0  # the request ended: the frame stays until then
        self._since = 0.0  # when the frame shown was drawn
        self._lost = False  # no window was in front at the last look
        self._shown: dict[str, Any] | None = None
        self._told = 0.0
        self._used = 0.0
        self._process: subprocess.Popen | None = None
        self._errors: Any = None
        self._failures = 0

    # --- any thread: never waits -----------------------------------------------------------------

    def begin(self) -> None:
        """A request starts."""
        if not self._enabled():
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="indicator", daemon=True)
            self._thread.start()
        self._jobs.put(self._begin)

    def event(self, kind: str, action: Any, spec: Any = None, *, reads: bool = False) -> None:
        """A tool is called (« tool ») or has answered (« result »); ``reads``: it only reads."""
        if self._thread is None:
            return
        if kind == "tool":
            target = target_of(action, spec)
            self._jobs.put(lambda: self._called(target, READING if reads else ACTING))
        elif kind == "result":
            tool, ok, text = action.tool, action.ok, action.result
            desktop = action.server == "desktop"
            self._jobs.put(lambda: self._answered(tool if desktop else "", ok, text))

    def asking(self, asked: bool) -> None:
        """The user is asked about the action under way, or has answered."""
        if self._thread is not None:
            self._jobs.put(lambda: self._set_asking(asked))

    def end(self) -> None:
        """The request is over."""
        if self._thread is not None:
            self._jobs.put(self._end)

    def stop(self) -> None:
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(3.0)
            self._thread = None

    # --- its thread ------------------------------------------------------------------------------

    def _run(self) -> None:
        going = True
        while going:
            try:
                going = self._step(POLL_S if self._active or self._work is not None else IDLE_S)
            except Exception:
                log.debug("Window indicator failed", exc_info=True)
                self._work = None
                self._draw(None)
        self._close()

    def _step(self, wait: float) -> bool:
        """What was told since the last look, then the frame; False: to stop."""
        try:
            jobs = [self._jobs.get(timeout=wait)]
        except queue.Empty:
            jobs = [self._tick]
        while not self._jobs.empty():  # all of it: a reading refused at once is never said done
            jobs.append(self._jobs.get())
        for job in jobs:
            if job is not None:
                job()
        self._refresh()
        return None not in jobs

    def _tick(self) -> None:
        if not self._active and self._work is None and time.monotonic() - self._used >= IDLE_S:
            self._close()

    def _begin(self) -> None:
        self._active, self._asking, self._concerned = True, False, False
        self._work = self._before = self._front = None
        self._used = time.monotonic()
        self._start()  # ready when the first window is known

    def _called(self, target: Target | None, kind: str) -> None:
        self._concerned = target is not None
        self._before = self._work
        if target is not None:
            self._work = _Work(target, kind)

    def _answered(self, tool: str, ok: bool, text: str) -> None:
        if self._concerned and not ok:  # refused, or impossible: nothing was read nor done
            self._work = self._before
        self._concerned = False
        if not ok or not tool:
            return
        first = text.split("\n", 1)[0]
        if tool == "read_window":
            windows = self._windows()
            if IN_FRONT in first:
                self._read = next((w.id for w in windows if w.active), None)
            else:
                title = READ_TITLE.search(first)
                self._read = next((w.id for w in windows if title and w.title == title[1]), None)
        elif NEW_WINDOW in text:  # opened by the action, and read in turn
            self._read = next((w.id for w in self._windows() if w.active and not is_own(w)), None)
            self._work = _Work(Target(READ), ACTING)

    def _set_asking(self, asked: bool) -> None:
        self._asking = asked

    def _end(self) -> None:
        now = time.monotonic()
        self._active = self._asking = False
        self._used = now
        self._until = max(now, (self._since if self._shown else now) + LINGER_S)

    def _refresh(self) -> None:
        """The frame as it must be now."""
        work = self._work
        if not self._active and (work is None or time.monotonic() >= self._until):
            self._work = None
            self._draw(None)
            return
        try:
            windows = self._windows()
        except (WindowsUnavailable, OSError) as exc:
            log.debug("No window list, no indicator: %s", exc)
            self._work = None
            self._draw(None)
            return
        front = next((w for w in windows if w.active), None)
        if front is not None and not is_own(front):
            self._front = front.id
        if work is None or (self._asking and not self._concerned):  # a question about no window
            self._draw(None)
            return
        if front is None and self._shown is not None and not self._lost:
            self._lost = True  # between two windows (a question just closed)
            return
        self._lost = front is None
        window = self._concerning(work, windows, front)
        if window is None or window.frame is None:
            self._draw(None)
            return
        work.window = window.id
        text, color = LOOKS[ASKING if self._asking else work.kind]
        own = [w.frame for w in windows if is_own(w) and w.frame and not w.minimized]
        self._draw(
            {
                "box": [round(v) for v in window.frame],
                "text": tr(text),
                "color": color,
                "holes": [[round(v) for v in (x, y - TITLE_BAR, w, h + TITLE_BAR)] for x, y, w, h in own],
            }
        )

    def _concerning(self, work: _Work, windows: list[Window], front: Window | None) -> Window | None:
        """The window to frame, if it is the one seen."""
        if front is None:
            return None
        if is_own(front):  # the question: the window it is about was just behind
            behind = work.window
            if behind is None and work.target.place == FRONT:  # COSMIC tells its windows in 0.3 s:
                behind = self._front  # the question may already be there
            elif behind is None and work.target.place == READ and self._read == self._front:
                behind = self._read
            known = next((w for w in windows if behind and w.id == behind), None)
            return known if self._asking and known is not None and not known.minimized else None
        if work.target.place == READ:
            return front if front.id == self._read else None
        if work.target.place == FRONT:
            return front if work.window in (None, front.id) else None
        return front if matches(front, work.target) else None

    # --- the program drawing it ------------------------------------------------------------------

    def _start(self) -> bool:
        if self._process is not None and self._process.poll() is None:
            return True
        if self._process is not None:
            self._failed()
        if self._failures >= MAX_FAILURES:
            return False
        self._errors = tempfile.TemporaryFile()  # noqa: SIM115 (closed with the program)
        try:
            self._process = subprocess.Popen(
                self._command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._errors
            )
        except OSError as exc:
            log.warning("Window indicator not started: %s", exc)
            self._failures = MAX_FAILURES
            return False
        return True

    def _failed(self) -> None:
        self._failures += 1
        self._errors.seek(0)
        said = self._errors.read().decode(errors="replace")[-1000:]
        log.warning("Window indicator stopped (%s): %s", self._process.returncode, said.strip())
        self._close()

    def _draw(self, state: dict[str, Any] | None) -> None:
        now = time.monotonic()
        if state == self._shown and (state is None or now - self._told < BEAT_S):
            return
        if state is not None and not self._start():
            self._work = None
            return
        if state is not None and (self._shown is None or state["text"] != self._shown["text"]):
            self._since = now
        self._shown, self._told = state, now
        if self._process is None:
            return
        try:
            self._process.stdin.write(json.dumps(state).encode() + b"\n")
            self._process.stdin.flush()
        except OSError:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._process.wait(1.0)
            self._shown = None
            self._failed()

    def _close(self) -> None:
        process, self._process = self._process, None
        self._shown = None
        if process is None:
            return
        with contextlib.suppress(OSError):
            process.stdin.close()
        try:
            process.wait(2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        self._errors.close()


def create(enabled: Callable[[], bool]) -> Indicator | None:
    """None where it cannot be drawn: Windows (for now), the tests."""
    if sys.platform != "linux" or os.environ.get(wayland.NO_DESKTOP_ENV):
        return None
    return Indicator(enabled)
