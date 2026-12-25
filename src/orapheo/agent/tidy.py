"""The desktop put back as it was after a request: what it opened only as a means, closed.

A request leaves behind what its tools opened: the tab of a web search, the page a macro read,
the file opened in an editor to be written. The agent notes, after each tool call, the
windows (compositor) and the browser tabs (accessibility) that were not there before, with
whether they are to be kept:

- the opening tools say it with ``keep_open``, given by the model (the user's choice, 14
  December 2026): a search's tab is closed by default, what ``open_url``, ``open_path``,
  ``launch_app`` open is kept by default (« ouvre le document » is the goal of the request);
- what a click or keys open (a link opening a new tab, Pronote) follows the page it came from:
  the last opening's choice;
- anything else (a mail tool opening the Gmail tab it keeps for later) is kept.

In a macro, a fixed rule instead of the model's choice (the user's, 15 December 2026, after
the model kept toutatice.fr and an editor in two macros): everything it opens is closed, except
what its last steps open when they are all to open or show something (« ouvrir TP.odt »; « open
the browser », « open the Documents folder »: both, 17 December 2026), and everything when a
step says to leave it open (« laisser le document ouvert »). The words are French and English.

At the end, the items to close are closed politely, tabs first (by their own « close » button),
then windows (a close request, as their close button does). Never closed (the user's rules):

- what was there before the request (a tab keeps its accessibility id when its page changes,
  probed on 15 December 2026: a user's tab the request navigated is never taken for a new one);
- what the user changed meanwhile: its title is no longer the one seen after the assistant's
  last action;
- what asks a question on closing (unsaved changes, « Quitter la page ? »): the question is
  cancelled and the window left;
- a browser window: its tabs are dealt with one by one.

Linux only for now (COSMIC's window list and AT-SPI); elsewhere nothing is closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

KEEP_ARG = "keep_open"
# Opening tools (server, name) -> kept by default
OPENING = {
    ("web", "web_search"): False,
    ("web", "open_url"): True,
    ("files", "open_path"): True,
    ("apps", "launch_app"): True,
    ("apps", "open_project"): True,
}
# Tools whose effects follow the last opening's choice (a click opening a tab)
FOLLOWING = {("desktop", tool) for tool in ("act", "click_number", "press_keys", "type_text")}
BROWSERS = ("firefox", "librewolf", "waterfox", "floorp", "zen", "chromium", "chrome", "brave", "vivaldi")
CLOSE_WAIT_S = 2.0
POLL_S = 0.1
CLOSE_BUTTONS = ("fermer", "close")
STAY_BUTTONS = ("rester sur la page", "stay on page")

# A macro's step opening or showing something for the user, or saying to leave it open
OPEN_WORDS = re.compile(r"\b(ouvr|affich|montr|lanc|demarr|open|show|display|launch|bring up)")
LEAVE_OPEN = re.compile(r"\b(laiss|gard)\w*\b.*\bouvert|\b(leave|leaving|keep|keeping)\b.*\bopen\b")

KEEP_SEARCH = (
    "true seulement si l'utilisateur veut voir les résultats à l'écran ; sinon (par défaut) l'onglet est "
    "refermé à la fin de la demande"
)
KEEP_OPENED = (
    "false si ce qui s'ouvre ne sert qu'à lire ou agir pour la suite de la demande (refermé à la fin de "
    "la demande) ; true (par défaut) si l'utilisateur veut le voir (« ouvre… », « montre-moi… »)"
)
TIDY_RULE = (
    "\nCe que tu ouvres seulement pour lire ou agir pour la suite de la demande (keep_open=false) est "
    "refermé à la fin de la demande ; ce que l'utilisateur veut voir (« ouvre… », « montre-moi… », un "
    "document ou une page qui est le but de la demande) reste ouvert (keep_open=true)."
)


def macro_keeps(steps: list[str], current: int) -> bool:
    """Whether what a macro opens during its step ``current`` (from 1) is kept: that step and
    all the following ones open or show something (a model doing step 2 before marking step 1
    done still keeps it), or a step says to leave it open."""
    from orapheo.userdirs import normalize

    texts = [normalize(s) for s in steps]
    if any(LEAVE_OPEN.search(t) for t in texts):
        return True
    first = len(texts)  # the first of the last steps all opening something
    while first > 0 and OPEN_WORDS.search(texts[first - 1]):
        first -= 1
    return first < len(texts) and current > first


def opening_default(server: str, name: str) -> bool | None:
    """Kept by default (True/False) for an opening tool, None for another."""
    return OPENING.get((server, name))


def with_keep_open(tool: dict[str, Any], server: str) -> dict[str, Any]:
    """An opening tool as offered to the model, with its ``keep_open`` argument."""
    name = tool["function"]["name"]
    default = opening_default(server, name)
    if default is None:
        return tool
    parameters = dict(tool["function"].get("parameters") or {"type": "object"})
    properties = dict(parameters.get("properties") or {})
    properties[KEEP_ARG] = {"type": "boolean", "description": KEEP_OPENED if default else KEEP_SEARCH}
    parameters["properties"] = properties
    return {**tool, "function": {**tool["function"], "parameters": parameters}}


@dataclass
class Seen:
    """A window or a browser tab, as the desktop shows it."""

    kind: str  # "window" or "tab"
    ref: Any  # the compositor's window id, or the tab's accessibility reference
    title: str
    browser: bool = False  # a browser's window (its tabs are closed, never the window)
    holder: Any = None  # a tab: its window's accessibility reference


@dataclass
class Opened:
    """What the request opened."""

    seen: Seen
    keep: bool
    tool: str

    @property
    def label(self) -> str:
        what = "onglet" if self.seen.kind == "tab" else "fenêtre"
        return f"{what} « {self.seen.title} »"


class Desktop:
    """What the desktop shows and how to close it (Linux: COSMIC and AT-SPI). Tests give another."""

    def __init__(self, windows: Callable[[], list[Any] | None] | None = None) -> None:
        self._windows = windows  # the service's WindowWatcher (at once); else asked (~0.25 s)
        self._a11y: Any = None
        self._stack: contextlib.AsyncExitStack | None = None

    async def open(self) -> bool:
        if sys.platform != "linux":
            return False
        from orapheo.desktop.atspi import Accessibility, AccessibilityUnavailable

        self._stack = contextlib.AsyncExitStack()
        try:
            self._a11y = await self._stack.enter_async_context(Accessibility())
        except (AccessibilityUnavailable, OSError) as exc:
            log.debug("Tabs not followed: %s", exc)
            self._a11y = None
        return True

    async def close(self) -> None:
        if self._stack is not None:
            with contextlib.suppress(Exception):
                await self._stack.aclose()
        self._stack, self._a11y = None, None

    def windows(self) -> list[Seen] | None:
        from orapheo.desktop import wayland
        from orapheo.userdirs import normalize

        try:
            found = self._windows() if self._windows is not None else None
            if found is None:
                found = wayland.list_windows()
        except (wayland.WindowsUnavailable, OSError):
            return None
        if any(w.by_app for w in found):  # some are missing, and none could be closed
            return None
        return [
            Seen("window", w.id, w.title, any(b in normalize(w.app_id or "") for b in BROWSERS))
            for w in found
            if w.id
        ]

    async def tabs(self) -> list[Seen] | None:
        if self._a11y is None:
            return None
        from orapheo.desktop.tree import clean
        from orapheo.userdirs import normalize

        try:
            windows = [w for w in await self._a11y.windows() if any(b in normalize(w.app) for b in BROWSERS)]
            found = []
            for window in windows:
                _, tabs = await self._a11y.documents(window.ref)
                found += [Seen("tab", t.ref, clean(t.name), holder=window.ref) for t in tabs]
        except Exception as exc:  # a browser closing meanwhile, the bus gone
            log.debug("Tabs not read: %s", exc)
            return None
        return found

    async def close_tab(self, seen: Seen) -> bool:
        """Its own « Fermer l'onglet » button clicked."""
        button = await self._button(seen.ref, CLOSE_BUTTONS, max_nodes=20)
        return button is not None and await self._click(button)

    async def stay(self, seen: Seen) -> bool:
        """« Quitter la page ? » answered « Rester sur la page »."""
        button = await self._button(seen.holder, STAY_BUTTONS, max_nodes=3000)
        return button is not None and await self._click(button)

    async def _button(self, ref: Any, names: tuple[str, ...], max_nodes: int) -> Any:
        from orapheo.desktop.tree import clean
        from orapheo.userdirs import normalize

        if self._a11y is None or ref is None:
            return None
        try:
            root = await self._a11y.tree(ref, max_nodes=max_nodes)
        except Exception:
            return None
        stack = [root]
        while stack:
            node = stack.pop()
            if node.role in ("button", "push button") and normalize(clean(node.name)).startswith(names):
                return node.ref
            stack.extend(node.children)
        return None

    async def _click(self, ref: Any) -> bool:
        from orapheo.gmailweb import click

        try:
            return await click(self._a11y, ref)
        except Exception:
            return False

    def close_window(self, seen: Seen) -> None:
        from orapheo.desktop import wayland

        with contextlib.suppress(wayland.WindowsUnavailable, OSError):
            wayland.close(seen.ref)

    def cancel_question(self, seen: Seen) -> None:
        """A question shown inside the window (« Enregistrer les modifications ? »): Échap."""
        from orapheo.desktop import keys, wayland

        try:
            wayland.activate(seen.ref)
            time.sleep(0.3)
            front = wayland.active_window_id()
            if front == seen.ref and keys.available():
                keys.press("Escape")
        except (wayland.WindowsUnavailable, OSError, RuntimeError, ValueError):
            pass


@dataclass
class Tidy:
    """Follows what one request opens, and closes what it opened only as a means."""

    desktop: Any = None  # Desktop, or a test's
    enabled: Callable[[], bool] = lambda: True
    active: bool = False
    known: set[tuple[str, Any]] = field(default_factory=set)  # (kind, ref) there before, or noted
    opened: list[Opened] = field(default_factory=list)
    follow: bool = True  # what a click opens is kept as the last opening was

    async def begin(self) -> None:
        """At the start of a request: what is there already."""
        self.active, self.known, self.opened, self.follow = False, set(), [], True
        if self.desktop is None or not self.enabled():
            return
        try:
            if not await self.desktop.open():
                return
            shown = await self._shown()
        except Exception:
            log.exception("Desktop not followed for this request")
            return
        if shown is None:
            await self.desktop.close()
            return
        self.known = {(s.kind, s.ref) for s in shown}
        self.active = True

    async def drop(self) -> None:
        """The request stopped: nothing closed."""
        if self.active:
            self.active = False
            with contextlib.suppress(Exception):
                await self.desktop.close()

    async def _shown(self) -> list[Seen] | None:
        windows = await asyncio.to_thread(self.desktop.windows)
        tabs = await self.desktop.tabs()
        if windows is None and tabs is None:
            return None
        return (windows or []) + (tabs or [])

    def keep_for(
        self, server: str, tool: str, arguments: dict[str, Any] | None, macro: bool | None = None
    ) -> bool:
        """``macro``: a macro's fixed rule (macro_keeps), in place of ``keep_open``."""
        default = opening_default(server, tool)
        if default is not None:
            value = (arguments or {}).get(KEEP_ARG)
            keep = macro if macro is not None else value if isinstance(value, bool) else default
            self.follow = keep
            return keep
        if (server, tool) in FOLLOWING:
            return macro if macro is not None else self.follow
        return True

    async def after(
        self, server: str, tool: str, arguments: dict[str, Any] | None, macro: bool | None = None
    ) -> None:
        """After a tool call: what appeared is noted, with whether to keep it."""
        if not self.active:
            return
        keep = self.keep_for(server, tool, arguments, macro)
        try:
            shown = await self._shown()
        except Exception:
            log.exception("Desktop not read after %s", tool)
            return
        if shown is None:
            return
        self._note(shown, keep, tool, opening=opening_default(server, tool) is not None)

    def _note(
        self, shown: list[Seen], keep: bool, tool: str, *, opening: bool = False, refresh: bool = True
    ) -> None:
        """``refresh``: the titles seen now are those the assistant left (after its own call);
        not at the end, where a title changed since is the user's doing."""
        now = {(s.kind, s.ref): s for s in shown}
        for item in self.opened if refresh else ():
            seen = now.get((item.seen.kind, item.seen.ref))
            if seen is None:
                continue
            if opening and keep and seen.title != item.seen.title:
                item.keep = True  # shown again by an opening the user wants to see (same tab)
            item.seen = seen  # its title after the assistant's own action
        for key, seen in now.items():
            if key not in self.known:
                self.known.add(key)
                self.opened.append(Opened(seen, keep, tool))
                log.info("Opened by %s: %s (%s)", tool, seen.kind, "kept" if keep else "to close")

    async def end(self) -> list[str]:
        """At the end of the request: what it opened as a means closed. Returns what was closed,
        then what was left and why (« laissé : … »)."""
        if not self.active:
            return []
        self.active = False
        said: list[str] = []
        try:
            shown = await self._shown()
            if shown is not None:
                self._note(shown, self.follow, "fin", refresh=False)  # appeared after the last call
                now = {(s.kind, s.ref): s for s in shown}
                for kind in ("tab", "window"):
                    for item in [i for i in self.opened if i.seen.kind == kind and not i.keep]:
                        said += await self._close(item, now)
        except Exception:
            log.exception("Desktop not tidied")
        finally:
            await self.desktop.close()
        return said

    async def _close(self, item: Opened, now: dict[tuple[str, Any], Seen]) -> list[str]:
        seen = now.get((item.seen.kind, item.seen.ref))
        if seen is None:
            return []  # already closed (by the model, the user, or with its window)
        if seen.title != item.seen.title:
            log.info("Left open, changed since the assistant's last action: %s", item.label)
            return [f"laissé : {item.label} (changé entre-temps)"]
        if seen.kind == "window" and seen.browser:
            return []
        if seen.kind == "tab":
            if not await self.desktop.close_tab(seen):
                return [f"laissé : {item.label} (pas de bouton de fermeture)"]
            if await self._gone(seen):
                return [f"fermé : {item.label}"]
            await self.desktop.stay(seen)
            return [f"laissé : {item.label} (la page demandait de rester)"]
        before = {(s.kind, s.ref) for s in now.values()}
        await asyncio.to_thread(self.desktop.close_window, seen)
        if await self._gone(seen):
            return [f"fermé : {item.label}"]
        windows = await asyncio.to_thread(self.desktop.windows) or []
        questions = [w for w in windows if ("window", w.ref) not in before]
        for question in questions:  # « Enregistrer les modifications ? »: cancelled
            await asyncio.to_thread(self.desktop.close_window, question)
        if not questions:
            await asyncio.to_thread(self.desktop.cancel_question, seen)
        return [f"laissé : {item.label} (question à la fermeture, annulée)"]

    async def _gone(self, seen: Seen) -> bool:
        deadline = time.monotonic() + CLOSE_WAIT_S
        while True:
            await asyncio.sleep(POLL_S)
            if seen.kind == "tab":
                present = await self.desktop.tabs()
            else:
                present = await asyncio.to_thread(self.desktop.windows)
            if present is not None and all(s.ref != seen.ref for s in present):
                return True
            if time.monotonic() >= deadline:
                return False
