"""Desktop tools: the open windows and what they show, so the model sees the result of its actions.

- ``list_windows`` and ``focus_window``: from the compositor (COSMIC), every window, including
  those of programs that do not publish their content;
- ``read_window``: the content of a window through its accessibility tree (buttons, fields,
  links, menus, tabs, texts), numbered. It is sent to the model's provider: confirmed by
  default (``[permissions] tools``), never done for the programs of ``[desktop] never_read``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
import re
import sys
import time
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from orapheo.desktop import badges, clipboard, irreversible, wayland
from orapheo.desktop import keys as keyboard
from orapheo.desktop.atspi import (
    ACTION,
    BUSY,
    CHECKED,
    EDITABLE,
    EDITABLE_TEXT,
    FOCUSED,
    PRESSED,
    TEXT,
    Accessibility,
    AccessibilityUnavailable,
    AppWindow,
    Node,
    Ref,
    enable,
)
from orapheo.desktop.recommended import ROLES
from orapheo.desktop.tree import INTERACTIVE, UNNAMED_FIELD, Numbers, changes, clean, render
from orapheo.desktop.wayland import Window, WindowsUnavailable, activate
from orapheo.mcp_servers._common import DESTRUCTIVE, OPENS, READ_ONLY, buttons_only, desktop_settings
from orapheo.mcp_servers.apps import MIN_SCORE, score
from orapheo.userdirs import mask_private, normalize

if sys.platform == "win32":  # UI Automation, with the same interface
    from orapheo.desktop.uia import Accessibility

log = logging.getLogger(__name__)

server = MCPServer("desktop", log_level="WARNING")  # expected tool errors are not logged

MAX_CHARS = 6000  # of a window's content, for the model
LAZY_WAIT_S = 0.6  # Chromium builds its tree on the first reading


@dataclass
class Reading:
    """The last window read: the actions designate its elements by their number."""

    ref: Ref  # the window's node
    app: str
    title: str
    text: str  # the whole window (all its parts): compared after an action
    numbers: Numbers
    part: int = 1
    window_id: str | None = None  # the compositor's window: found again when its title changes


last_read: Reading | None = None
_numbers: dict[Ref, Numbers] = {}  # per window, kept between readings
# Titles each window (compositor's id) had when read or acted on: a browser's changes with
# each page, the model asks for it by an older one (« toutatice » once on Pronote)
_titles: dict[str, list[str]] = {}
MAX_TITLES = 20


def _seen(window_id: str | None, title: str) -> None:
    if not window_id or not title:
        return
    titles = _titles.setdefault(window_id, [])
    if title in titles:
        titles.remove(title)
    titles.append(title)
    del titles[:-MAX_TITLES]


def _former(windows: list[Window], name: str) -> tuple[Window, str] | None:
    """The window once read under a title ``name`` matches, still open with another title:
    (the window, that title). The most recently seen first."""
    folded = normalize(name)
    if not folded:
        return None
    found = []
    for window in windows:
        for i, title in enumerate(_titles.get(window.id, [])):
            if folded in normalize(title):
                found.append((i - len(_titles[window.id]), window, title))
    if not found:
        return None
    _, window, title = max(found, key=lambda f: f[0])
    return window, title


def _controls_only(root: Node, *titles: str) -> bool:
    """A page read only for its buttons, links and fields ([desktop] buttons_only)."""
    return buttons_only(clean(root.name), *titles)


def _compositor_windows() -> list[Window] | None:
    try:
        return wayland.list_windows()
    except (WindowsUnavailable, OSError) as exc:
        log.debug("No window list: %s", exc)
        return None


def _same_title(a: str, b: str) -> bool:
    """Two titles of one window (one may be cut). An empty title matches none: every title
    « starts with » it (a COSMIC file dialog, untitled, was taken for VSCodium)."""
    a, b = " ".join(a.split()), " ".join(b.split())
    return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))


def _published(window: Window, published: list[AppWindow], windows: list[Window]) -> AppWindow | None:
    """The accessibility tree of a compositor window, matched on the title. A frame without a
    title (AccessKit: WordCraft…) is matched on the program, when it has a single window."""
    found = next((p for p in published if _same_title(p.title, window.title)), None)
    if found is not None:
        return found
    untitled = [p for p in published if not p.title.strip() and _same_app(p.app, window)]
    if len(untitled) != 1:
        return None
    alone = sum(w.app_id == window.app_id for w in windows) == 1
    # a program's only untitled window on both sides (LibreOffice's « vérification terminée »
    # beside its document): the same window
    only_untitled = (
        not window.title.strip()
        and sum(w.app_id == window.app_id and not w.title.strip() for w in windows) == 1
    )
    return untitled[0] if alone or only_untitled else None


def _same_app(app: str, window: Window) -> bool:
    name = normalize(app)
    return bool(name) and name in (
        normalize(_app_label(window)),
        normalize(window.app_id.removesuffix(".desktop")),
    )


def _app_label(window: Window) -> str:
    return window.label


NO_MATCH = "aucune fenêtre ne correspond à"


def _pick(windows: list[Window], name: str) -> Window:
    ranked = sorted(
        ((max(score(name, _app_label(w), w.app_id), 0.95 * score(name, w.title)), w) for w in windows),
        key=lambda sw: -sw[0],
    )
    if not ranked or ranked[0][0] < MIN_SCORE:
        # a word of the title is enough (« la fenêtre Wikipédia »)
        folded = normalize(name)
        found = [w for w in windows if folded and folded in normalize(f"{w.title} {w.app_id}")]
        if not found:
            names = "; ".join(f"{_app_label(w)} « {w.title} »" for w in windows)
            raise ToolError(f"{NO_MATCH} « {name} ». Fenêtres ouvertes : {names}")
        return found[0]
    best = ranked[0][0]
    tied = [w for s, w in ranked if s >= best - 0.02]
    return next((w for w in tied if w.active), tied[0])


def _never_read(*names: str) -> bool:
    folded = normalize(" ".join(names))
    return any(normalize(p) in folded for p in desktop_settings().never_read if p.strip())


def _recommended_names() -> str:
    names = []
    for role in ROLES:
        if role.install not in names:
            names.append(role.install)
    return ", ".join(names)


# --- tools ------------------------------------------------------------------------------------


def _masked(tool):
    """User and machine names hidden from what the tool returns (window titles, contents)."""
    if inspect.iscoroutinefunction(tool):

        @functools.wraps(tool)
        async def wrapper(*args, **kwargs):
            try:
                return mask_private(await tool(*args, **kwargs))
            except ToolError as exc:
                raise ToolError(mask_private(str(exc))) from None

    else:

        @functools.wraps(tool)
        def wrapper(*args, **kwargs):
            try:
                return mask_private(tool(*args, **kwargs))
            except ToolError as exc:
                raise ToolError(mask_private(str(exc))) from None

    return wrapper


@server.tool(annotations=READ_ONLY)
@_masked
async def list_windows() -> str:
    """Lister les fenêtres ouvertes : programme, titre, celle au premier plan, et si leur \
contenu est lisible avec read_window."""
    windows = _compositor_windows()
    published = await _published_windows()
    if windows is None:
        if published is None:
            raise ToolError("liste des fenêtres indisponible sur ce bureau")
        lines = [f"- {p.app} « {p.title} »{' (active)' if p.active else ''}" for p in published]
        return "Fenêtres dont le contenu est lisible :\n" + "\n".join(lines)
    if not windows:
        return "Aucune fenêtre ouverte."
    lines = []
    for w in windows:
        flags = []
        if w.active:
            flags.append("au premier plan")
        if w.minimized:
            flags.append("réduite")
        readable = published is not None and _published(w, published, windows) is not None
        flags.append("contenu lisible" if readable else "contenu non lisible")
        lines.append(f"- {_app_label(w)} « {w.title} » ({', '.join(flags)})")
    if any(w.by_app for w in windows):
        front = "" if windows[0].active else " ; celle au premier plan n'est pas connue"
        return f"Fenêtres connues (d'autres peuvent être ouvertes{front}) :\n" + "\n".join(lines)
    return "Fenêtres ouvertes :\n" + "\n".join(lines)


async def _published_windows() -> list[AppWindow] | None:
    if not desktop_settings().read_windows:
        return None
    try:
        async with Accessibility() as a11y:
            return await a11y.windows()
    except AccessibilityUnavailable as exc:
        log.debug("No accessibility: %s", exc)
        return None


@_masked
async def read_window(
    window: Annotated[
        str | None, Field(description="Programme ou partie du titre ; si absent, la fenêtre au premier plan")
    ] = None,
    query: Annotated[
        str | None, Field(description="Ne garder que les éléments contenant ces mots (onglet, bouton…)")
    ] = None,
    part: Annotated[int, Field(description="Partie à lire quand la fenêtre est longue (1, 2…)")] = 1,
) -> str:
    """Lire le contenu d'une fenêtre : boutons, champs, liens, menus, onglets et textes, \
numérotés et indentés. Une page web est lue en entier, même hors de l'écran (en plusieurs \
parties si elle est longue) ; un document LibreOffice seulement pour la partie affichée : \
faire défiler avec press_keys « page suivante » puis relire. Sert à trouver une information \
affichée ou à vérifier le résultat d'une action."""
    settings = desktop_settings()
    if not settings.read_windows:
        raise ToolError("lecture des fenêtres désactivée dans la configuration")
    windows = _compositor_windows()
    renamed = ""
    try:
        async with Accessibility() as a11y:
            published = await a11y.windows()
            try:
                target_title, app, active, ref, window_id = _target(windows, published, window)
            except ToolError as exc:
                former = _former(windows or [], window or "") if NO_MATCH in str(exc) else None
                if former is None:
                    raise
                target_title, app, active, ref, window_id = _target(windows, published, window, former[0])
                renamed = f" (titre changé depuis « {former[1]} »)"
            if _never_read(app, target_title):
                raise ToolError(f"lecture de « {target_title} » interdite par la configuration ({app})")
            root = await a11y.tree(ref)
            if _size(root) <= 2:  # Chromium, Electron: the tree is built on the first reading
                await asyncio.sleep(LAZY_WAIT_S)
                root = await a11y.tree(ref)
    except AccessibilityUnavailable as exc:
        raise ToolError(f"lecture des fenêtres indisponible : {exc}") from exc
    rendered = _remember(ref, app, target_title, root, part=1 if query else part, window_id=window_id)
    if query:
        rendered = render(root, query=query, max_chars=MAX_CHARS, numbers=last_read.numbers, part=part,
                          hide_background_tabs=settings.hide_background_tabs,
                          controls_only=_controls_only(root, target_title))  # fmt: skip
    where = renamed + (" (au premier plan)" if active else "")
    if _hidden_editor(root):
        where += f" ; {EDITOR_HIDDEN}"
    if query and not rendered.shown:
        return f"Rien ne contient « {query} » dans la fenêtre « {target_title} »{where}."
    if rendered.total <= 1:
        return (
            f"La fenêtre « {target_title} » ({app}) ne publie que son cadre : pas de contenu lisible. "
            "Un programme Chromium ou Electron lancé hors de l'assistant doit être relancé par lui."
        )
    return f"Fenêtre « {target_title} » ({app}){where} :\n{rendered.text}"


SCREEN_READER_KEY = re.compile(r"Alt\+F4\b")
EDITOR_HIDDEN = (
    "ATTENTION : le texte de l'éditeur n'est pas publié, le mode « lecteur d'écran » de VS Code / "
    "VSCodium est désactivé. Pour lire ou modifier le fichier, l'activer avec press_keys « shift+alt+F4 » "
    "dans cette fenêtre (réglage conservé par l'éditeur, en le disant à l'utilisateur), puis relire"
)


def _hidden_editor(node: Node) -> bool:
    """VS Code, VSCodium: outside their screen reader mode, the editor holds a sentence giving the
    shortcut that turns it on (« … use Shift+Alt+F4 ») instead of the file."""
    if node.role in ("entry", "text") and SCREEN_READER_KEY.search(node.name):
        return True
    return any(_hidden_editor(child) for child in node.children)


WHOLE = 10**9  # all the parts: the text compared after an action, never sent as such


def _whole(root: Node, numbers: Numbers) -> str:
    """The whole window, numbered in reading order (so are the parts then shown)."""
    hide = desktop_settings().hide_background_tabs
    return render(
        root, max_chars=WHOLE, numbers=numbers, hide_background_tabs=hide, controls_only=_controls_only(root)
    ).text


def _remember(ref: Ref, app: str, title: str, root: Node, part: int = 1, window_id: str | None = None):
    """Render the window (this part of it) and keep it as the last reading."""
    global last_read
    numbers = _numbers.setdefault(ref, Numbers())
    whole = _whole(root, numbers)
    rendered = render(root, max_chars=MAX_CHARS, numbers=numbers, part=part,
                      hide_background_tabs=desktop_settings().hide_background_tabs,
                      controls_only=_controls_only(root, title))  # fmt: skip
    last_read = Reading(ref, app, title, whole, numbers, part, window_id)
    _seen(window_id, title)
    return rendered


def _target(
    windows: list[Window] | None, published: list[AppWindow], name: str | None, chosen: Window | None = None
) -> tuple[str, str, bool, Ref, str | None]:
    """The window to read: (title, program, in front, accessibility node, compositor's id).
    ``chosen``: that window (found by an older title)."""
    if windows is not None:  # the compositor knows the active window and every window
        if not windows:
            raise ToolError("aucune fenêtre ouverte")
        if chosen is not None:
            window = chosen
        else:
            window = _pick(windows, name) if name else next((w for w in windows if w.active), None)
        if window is None:
            raise ToolError("aucune fenêtre au premier plan : préciser laquelle lire")
        found = _published(window, published, windows)
        if found is None:
            raise ToolError(
                f"la fenêtre « {window.title} » ({_app_label(window)}) ne publie pas son contenu : "
                "programme incompatible (applications COSMIC…) ou démarré avant l'activation de la "
                "lecture des fenêtres (le relancer). Applications qui se lisent bien : "
                f"{_recommended_names()}."
            )
        return window.title, found.app, window.active, found.ref, window.id
    if not published:
        raise ToolError("aucune fenêtre lisible")
    if name:
        ranked = sorted(published, key=lambda p: -max(score(name, p.app), 0.95 * score(name, p.title)))
        chosen = ranked[0]
    else:
        active = [p for p in published if p.active]
        if len(active) != 1:
            raise ToolError("fenêtre au premier plan inconnue : préciser laquelle lire")
        chosen = active[0]
    return chosen.title, chosen.app, chosen.active, chosen.ref, None


def _size(node: Node) -> int:
    return 1 + sum(_size(c) for c in node.children)


@server.tool(annotations=OPENS)
@_masked
def focus_window(
    window: Annotated[str, Field(description="Programme ou partie du titre de la fenêtre")],
) -> str:
    """Mettre une fenêtre au premier plan (elle sort aussi de la réduction)."""
    windows = _compositor_windows()
    if windows is None:
        raise ToolError("changement de fenêtre indisponible sur ce bureau")
    target = _pick(windows, window)
    try:
        activate(target.id)
    except (WindowsUnavailable, OSError) as exc:
        raise ToolError(f"impossible de passer à la fenêtre « {target.title} » : {exc}") from exc
    return f"Fenêtre « {target.title} » ({_app_label(target)}) au premier plan."


def _enable_accessibility() -> None:
    """Programs started from now on publish their content (persistent, as for a screen reader)."""
    try:
        if asyncio.run(enable()):
            log.info("Accessibility turned on: programs started from now on can be read")
    except AccessibilityUnavailable as exc:
        log.debug("Accessibility not turned on: %s", exc)


# --- acting ---------------------------------------------------------------------------------

SETTLE_S = 0.5  # before reading the window again after an action
SLOW_SETTLE_S = 1.5  # a page loading: one more reading
LOAD_WAIT_S = 15.0  # at most, for a browser to load the page an action opened (Pronote: slow)
LOAD_POLL_S = 0.5
# A browser's button while it loads (« Actualiser » once loaded): Firefox, Chromium (fr, en)
STOP_BUTTONS = {"arreter", "stop", "arreter le chargement de cette page", "stop loading this page"}


def _loading(node: Node) -> bool:
    """A browser still loading its page: its stop button shown, or its page busy, or shown
    without anything to use yet (loaded, but still built by its scripts: Pronote's « Connexion »
    page, seen live, before its home page)."""
    if node.role in ("push button", "button") and node.shown and normalize(clean(node.name)) in STOP_BUTTONS:
        return True
    if node.role == "document web" and node.shown:
        return node.has(BUSY) or not _usable(node)
    return any(_loading(child) for child in node.children)


def _usable(node: Node) -> bool:
    """Something named to click or fill below ``node``."""
    for child in node.children:
        if not child.shown:
            continue
        if (child.role in INTERACTIVE and clean(child.name or child.text)) or _usable(child):
            return True
    return False


DEFAULT_ACTIONS = ["press", "click", "activate", "jump", "switch", "toggle", "open", "select",
                   "cliquer", "appuyer", "activer", "ouvrir"]  # fmt: skip


def _default_action(actions: list[str]) -> int | None:
    folded = [normalize(a) for a in actions]
    for name in DEFAULT_ACTIONS:
        if name in folded:
            return folded.index(name)
    return next((i for i, a in enumerate(actions) if a), None)


def _matches_label(label: str, node: Node) -> bool:
    """The element the model names is the one behind the number (numbers can be stale). The
    model saw the names masked (« utilisateur » for the user's name): compared so."""
    wanted = normalize(clean(label))
    shown = normalize(clean(mask_private(f"{node.name} {node.text}")))
    if not clean(node.name) and wanted == normalize(UNNAMED_FIELD):  # an editor's unnamed body
        return EDITABLE_TEXT in node.interfaces
    return bool(wanted) and (wanted in shown or (shown and shown in wanted))


@_masked
async def act(
    element: Annotated[int, Field(description="Numéro de l'élément dans la dernière lecture")],
    label: Annotated[str, Field(description="Nom de l'élément tel qu'il apparaît dans la lecture")],
    action: Annotated[
        Literal["cliquer", "ouvrir", "saisir", "remplacer", "inserer", "cocher", "decocher"],
        Field(
            description="cliquer (bouton, lien, menu, onglet…) ; ouvrir, comme un double-clic (pièce "
            "jointe d'un mail, fichier ou élément d'une liste : un clic ne fait que le sélectionner) ; "
            "saisir dans un champ (remplace tout son texte) ; remplacer un passage ou inserer du texte "
            "dans un champ ou un document ; cocher, decocher"
        ),
    ] = "cliquer",
    text: Annotated[
        str | None,
        Field(
            description="Pour saisir : le texte du champ ; remplacer : le nouveau passage ; "
            "inserer : le texte ajouté"
        ),
    ] = None,
    find: Annotated[
        str | None,
        Field(
            description="Pour remplacer : le passage à changer, recopié de la lecture ; inserer : le passage "
            "après lequel (ou avant lequel) insérer, absent pour la fin. Il doit être unique dans le texte."
        ),
    ] = None,
    position: Annotated[
        Literal["apres", "avant"], Field(description="Pour inserer : après ou avant le passage find")
    ] = "apres",
    submit: Annotated[bool, Field(description="Pour saisir : valider ensuite avec Entrée")] = False,
    ctx: Context = None,
) -> str:
    """Agir sur un élément d'une fenêtre lue avec read_window, désigné par son numéro et son nom. \
Le résultat dit ce qui a changé dans la fenêtre (éléments apparus avec leurs numéros, disparus) \
ou quelle nouvelle fenêtre s'est ouverte. Dans un document (éditeur de texte), modifier avec \
remplacer ou inserer plutôt que saisir : seul le passage change. Une nouvelle ligne s'insère \
après une ligne avec un texte qui commence par un saut de ligne."""
    reading = last_read
    try:
        async with Accessibility() as a11y:
            node, found = None, ""
            ref = reading.numbers.refs.get(element) if reading is not None else None
            if ref is not None:
                try:
                    node = await a11y.element(ref)
                except (AccessibilityUnavailable, RuntimeError, TimeoutError):
                    node = None
            if node is None or not _matches_label(label, node):
                # a number guessed (after open_url, seen live) or stale: the element named so, if
                # only one has that name in the window in front (or the one read)
                named = await _by_label(a11y, label, reading)
                if named is not None:
                    reading, node, number = named
                    found = f"(n° {element} inexact : élément trouvé par son nom, n° {number}) "
                elif reading is None:
                    raise ToolError(
                        "aucune fenêtre lue : la lire d'abord avec read_window (les numéros viennent de sa "
                        "lecture, pas d'open_url ni de web_search)"
                    )
                elif node is None:
                    raise ToolError(
                        f"pas d'élément n° {element} dans la fenêtre « {reading.title} » : la relire"
                    )
                else:
                    current = clean(node.name) or clean(node.text)[:60] or "sans nom"
                    raise ToolError(
                        f"l'élément n° {element} est {node.role} « {current} », pas « {label} » : "
                        "relire la fenêtre (read_window) pour avoir les bons numéros"
                    )
            if _never_read(reading.app, reading.title):
                raise ToolError(f"action dans « {reading.title} » interdite par la configuration")
            pressed = action in ("cliquer", "ouvrir")
            if pressed and (problem := await _undoable_problem(a11y, node, reading, ctx)):
                raise ToolError(problem)
            before = _window_ids()
            if action in ("remplacer", "inserer"):
                done, acted = await _edit(a11y, node, action, text, find, position, reading), True
            else:
                done, acted = await _do(a11y, node, action, text, submit, reading)
            done = found + done
            return f"{done}\n{await _observe(a11y, reading, before)}" if acted else done
    except AccessibilityUnavailable as exc:
        raise ToolError(f"action impossible : {exc}") from exc


async def _by_label(
    a11y: Accessibility, label: str, reading: Reading | None
) -> tuple[Reading, Node, int] | None:
    """The only element named ``label`` (exactly, accents and case aside) in the window in front,
    else in the window last read: read again, (its reading, the element, its number)."""
    wanted = normalize(clean(label))
    if not wanted:
        return None
    windows = _compositor_windows()
    published = await a11y.windows()
    places = []
    with contextlib.suppress(ToolError):  # no window in front: the one read only
        places.append(_target(windows, published, None))
    if reading is not None and all(p[3] != reading.ref for p in places):
        places.append((reading.title, reading.app, False, reading.ref, reading.window_id))
    for title, app, _active, ref, window_id in places:
        if _never_read(app, title):
            continue
        try:
            root = await a11y.tree(ref)
        except Exception:
            continue
        _remember(ref, app, title, root, window_id=window_id)
        numbers = last_read.numbers
        named = [n for n in _shown_nodes(root) if n.ref in numbers.by_ref and _shown_name(n) == wanted]
        if len(named) == 1:
            return last_read, named[0], numbers.by_ref[named[0].ref]
    return None


def _confirmed(ctx: Context | None) -> str:
    """The kind of irreversible action the user agreed to for this call (agent/agent.py)."""
    try:
        meta = ctx.request_context.meta if ctx is not None else None
    except (AttributeError, ValueError):
        return ""
    return str((meta or {}).get(irreversible.CONFIRMED_META) or "")


async def _undoable_problem(a11y: Accessibility, node: Node, reading: Reading, ctx: Context | None) -> str:
    """Why a click is not made: it cannot be undone (« Envoyer », « Payer », the « OK » of a
    « Supprimer définitivement ? » box) and the user has not agreed yet; "" to make it. Judged
    on the element's real name, not on the one the model gives."""
    name = clean(node.name) or clean(node.text)[:200]
    kind, message = irreversible.of_label(name), ""
    if not kind and irreversible.is_answer(name):
        with contextlib.suppress(Exception):  # unreadable now: the name alone decides
            message = _box_text(await a11y.tree(reading.ref), node.ref)
        kind = irreversible.of_question(message)
    if kind and _confirmed(ctx) != kind:
        return irreversible.refusal(irreversible.Irreversible(kind, name, reading.title, message[:200]))
    return ""


BOX_ROLES = {"dialog", "alert", "alert dialog", "option pane"}
MAX_BOX_TEXT = 1000  # a longer one is a page or a form, not a question


def _box_text(root: Node, ref: Ref) -> str:
    """The text of the smallest dialog box holding the element ``ref``; "" outside of one."""

    def path(node: Node) -> list[Node]:
        if node.ref == ref:
            return [node]
        for child in node.children:
            if below := path(child):
                return [node, *below]
        return []

    box = next((n for n in reversed(path(root)) if n.role in BOX_ROLES), None)
    if box is None:
        return ""
    said: list[str] = []

    def gather(node: Node) -> None:
        if node.role in INTERACTIVE:  # its buttons and fields: « Annuler », « Supprimer »
            return
        said.extend(t for t in (clean(node.name), clean(node.text)) if t and t not in said)
        for child in node.children:
            gather(child)

    gather(box)
    text = " ".join(said)
    return text if len(text) <= MAX_BOX_TEXT else ""


async def _check_keys(keys: str, active: Window | None, ctx: Context | None) -> None:
    """The same for keys: Ctrl+Enter, Shift+Delete, and Enter or Space on a focused button
    (« Envoyer » refused by the user must not be pressed with the keyboard instead)."""
    try:
        combos = keyboard.parse(keys)
    except keyboard.KeyNameError:
        return  # said by press
    kind = irreversible.of_keys(combos)
    if kind:
        if _confirmed(ctx) != kind:
            found = irreversible.Irreversible(kind, keys, active.title if active else "")
            raise ToolError(irreversible.refusal(found))
        return
    if combos[0] not in (([], "Return"), ([], "space")) or active is None:
        return
    if not desktop_settings().read_windows:
        return
    focused = None
    with contextlib.suppress(Exception):  # an unreadable window: nothing known of its focus
        async with Accessibility() as a11y:
            published = _published(active, await a11y.windows(), _compositor_windows() or [])
            if published is not None and not _never_read(published.app, active.title):
                root = await a11y.tree(published.ref)
                focused = next((n for n in _walk(root) if n.has(FOCUSED) and n.role in PRESSED_BY_KEY), None)
                if focused is not None:
                    reading = Reading(published.ref, published.app, active.title, "", Numbers())
                    problem = await _undoable_problem(a11y, focused, reading, ctx)
    if focused is not None and problem:
        raise ToolError(problem)


# Focused, these are pressed by Enter or Space
PRESSED_BY_KEY = {"push button", "button", "link", "menu item", "toggle button"}


def _shown_name(node: Node) -> str:
    """An element's name as the model saw it in a reading (masked), for comparing."""
    return normalize(clean(mask_private(node.name)) or clean(mask_private(node.text)))


def _shown_nodes(node: Node):
    yield node
    for child in node.children:
        if child.shown:
            yield from _shown_nodes(child)


async def _do(
    a11y: Accessibility, node: Node, action: str, text: str | None, submit: bool, reading: Reading
) -> tuple[str, bool]:
    """(what was done, whether anything was done)."""
    what = f"{node.role} « {clean(node.name) or clean(node.text)[:60]} »"
    if action == "saisir":
        if text is None:
            raise ToolError("texte à saisir manquant")
        if not node.has(EDITABLE) and EDITABLE_TEXT not in node.interfaces:
            raise ToolError(f"{what} n'est pas un champ de saisie")
        shown = "le texte" if node.role == "password text" else f"« {text} »"
        typed = f"Saisi {shown} dans {what}"
        if not await _write(a11y, node, text):
            await _type_with_keyboard(a11y, node, text, reading)
            typed += " (au clavier)"
        if not submit:
            return f"{typed}.", True
        if not await _bring_to_front(reading):  # the key goes to the window in front
            return f"{typed}, mais non validé : la fenêtre n'a pas pu passer au premier plan.", True
        await a11y.grab_focus(node.ref)
        await asyncio.to_thread(keyboard.press, "Entrée")
        return f"{typed} et validé.", True
    if action == "ouvrir":  # no double-click through accessibility: Enter on the element, focused
        if not await _bring_to_front(reading):  # the key goes to the window in front
            raise ToolError(f"{what} non ouvert : la fenêtre n'a pas pu passer au premier plan")
        if await _focus(a11y, node) is None:
            raise ToolError(f"{what} ne prend pas le focus : essayer cliquer")
        await asyncio.to_thread(keyboard.press, "Entrée")
        return f"Ouvert {what} (Entrée sur l'élément).", True
    if action in ("cocher", "decocher"):
        want = action == "cocher"
        if (node.has(CHECKED) or node.has(PRESSED)) == want:
            return f"{what} était déjà {'coché' if want else 'décoché'} : rien à faire.", False
    index = _default_action(node.actions) if ACTION in node.interfaces else None
    if index is None:
        raise ToolError(f"{what} ne se clique pas (essayer press_keys, ou un autre élément)")
    if not await a11y.do_action(node.ref, index):
        raise ToolError(f"{what} n'a pas réagi")
    verb = {"cocher": "Coché", "decocher": "Décoché"}.get(action, "Cliqué sur")
    return f"{verb} {what}.", True


# Characters the model may copy differently from the window (typography, spaces).
_VARIANTS = ["'’‘ʼ", '"«»“”', "-‐‑‒–—"]
_SPACES = "[ \\t\u00a0\u202f\u2009]"


def _passage_pattern(find: str) -> re.Pattern[str]:
    parts = []
    for chunk in re.split(r"(\s+)", find):
        if not chunk:
            continue
        if chunk.isspace():
            parts.append(f"{_SPACES}*\\n\\s*" if "\n" in chunk else f"{_SPACES}+")
            continue
        for char in chunk:
            group = next((v for v in _VARIANTS if char in v), None)
            parts.append(f"[{re.escape(group)}]" if group else re.escape(char))
    return re.compile("".join(parts))


def _locate(content: str, find: str, what: str) -> tuple[int, int]:
    """Where the passage is in the text: it must be there exactly once."""
    if not find.strip():
        raise ToolError("passage à chercher vide")
    found = list(_passage_pattern(find).finditer(content))
    if not found and find != find.strip():  # spaces around it the text does not have
        found = list(_passage_pattern(find.strip()).finditer(content))
    if not found:
        raise ToolError(f"« {find} » introuvable dans {what} : relire la fenêtre et recopier le passage")
    if len(found) > 1:
        raise ToolError(f"« {find} » se trouve {len(found)} fois dans {what} : donner un passage plus long")
    return found[0].start(), found[0].end()


async def _edit(
    a11y: Accessibility, node: Node, action: str, text: str | None, find: str | None, position: str,
    reading: Reading,
) -> str:  # fmt: skip
    """Replace a passage or insert text, without rewriting the rest of the field."""
    what = f"{node.role} « {clean(node.name) or UNNAMED_FIELD} »"
    if EDITABLE_TEXT not in node.interfaces and not node.has(EDITABLE):
        raise ToolError(f"{what} n'est pas un champ de saisie")
    if text is None or (action == "inserer" and not text):
        raise ToolError("texte manquant")
    content = node.text
    if action == "remplacer":
        if find is None:
            raise ToolError("passage à remplacer manquant (find)")
        start, end = _locate(content, find, what)
        passage = content[start:end]
        done = (
            f"Remplacé « {passage} » par « {text} » dans {what}"
            if text
            else f"Supprimé « {passage.strip()} » dans {what}"
        )
    # On the keyboard, the passage typed over: placing the cursor is accepted but ignored by
    # VSCodium, and a selected line break misplaces the text; so the passage next to the
    # insertion is selected and typed again with it.
    typed = (start, end, text) if action == "remplacer" else None
    if action == "inserer" and find:
        anchor_start, anchor_end = _locate(content, find, what)
        anchor = content[anchor_start:anchor_end]
        after = position == "apres"
        start = end = anchor_end if after else anchor_start
        typed = (anchor_start, anchor_end, anchor + text if after else text + anchor)
        done = f"Inséré « {text} » {'après' if after else 'avant'} « {find.strip()} » dans {what}"
    elif action == "inserer":
        start = end = len(content.rstrip("\n"))  # before the file's last line break
        typed = (start - 1, start, content[start - 1] + text) if start else (0, 0, text)
        done = f"Inséré « {text} » à la fin de {what}"
    expected = content[:start] + text + content[end:]
    if not await _edit_directly(a11y, node, start, end, text, expected):
        await _edit_with_keyboard(a11y, node, *typed, reading)
        if not await _edited(a11y, node, content, start, end, text):
            raise ToolError(
                f"{done.lower()} au clavier, mais le résultat n'est pas celui attendu : relire la fenêtre"
            )
        done += " (au clavier)"
    return f"{done}."


async def _edit_directly(
    a11y: Accessibility, node: Node, start: int, end: int, text: str, expected: str
) -> bool:
    """Through the accessibility interface, checked; the text is put back if it went wrong."""
    if EDITABLE_TEXT not in node.interfaces:
        return False
    try:
        if end > start and not await a11y.delete_text(node.ref, start, end):
            return False
        if text and not await a11y.insert_text(node.ref, start, text):
            return await _restore(a11y, node)
        after = await a11y.element(node.ref)
    except (AccessibilityUnavailable, RuntimeError, TimeoutError):
        return await _restore(a11y, node)
    return after.text == expected or await _restore(a11y, node)


async def _restore(a11y: Accessibility, node: Node) -> bool:
    """The direct edit failed half-way (web applications…): back to the text read before."""
    try:
        if (await a11y.element(node.ref)).text != node.text and not await a11y.set_text(node.ref, node.text):
            raise ToolError(
                "la modification a échoué et le texte n'a pas pu être rétabli : relire la fenêtre"
            )
    except (AccessibilityUnavailable, RuntimeError, TimeoutError) as exc:
        raise ToolError(f"la modification a échoué ({exc}) : relire la fenêtre") from exc
    return False


EDIT_CHECK_S = 1.5  # an editor may show the typed text a moment later (VSCodium)


async def _edited(a11y: Accessibility, node: Node, content: str, start: int, end: int, text: str) -> bool:
    """The passage was changed: the whole text as expected, or the change with the text around it
    (VSCodium only shows a page of the file, which may move)."""
    expected = content[:start] + text + content[end:]
    around = content[max(0, start - 40) : start] + text + content[end : end + 40]
    deadline = asyncio.get_running_loop().time() + EDIT_CHECK_S
    while True:
        try:
            after = (await a11y.element(node.ref)).text
        except (AccessibilityUnavailable, RuntimeError, TimeoutError):
            after = ""
        if after == expected or (around.strip() and after.count(around) == 1):
            return True
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.1)


async def _edit_with_keyboard(
    a11y: Accessibility, node: Node, start: int, end: int, text: str, reading: Reading
) -> None:
    """Select the passage and type over it, once the field has the focus."""
    what = f"{node.role} « {clean(node.name) or UNNAMED_FIELD} »"
    if not keyboard.available():
        raise ToolError(f"{what} n'accepte pas la modification directe, et aucun clavier virtuel n'existe")
    if not await _bring_to_front(reading):
        raise ToolError(
            f"la fenêtre « {reading.title} » n'a pas pu passer au premier plan : rien n'a été modifié"
        )
    field = await _focus(a11y, node)
    if field is None:
        raise ToolError(f"{what} n'a pas pris le focus : rien n'a été modifié")
    try:
        if not await a11y.select_text(node.ref, end - start, start):
            raise ToolError(f"impossible de sélectionner le passage dans {what} : rien n'a été modifié")
        if text:
            await asyncio.to_thread(keyboard.type_text, text)
        else:
            await asyncio.to_thread(keyboard.press, "Suppr")
    except ToolError:
        raise
    except Exception as exc:
        log.warning("Editing %s failed", what, exc_info=True)
        raise ToolError(f"modification au clavier dans {what} impossible : {exc}") from exc


async def _write(a11y: Accessibility, node: Node, text: str) -> bool:
    """Replace the field's text directly, and check it took (web applications may ignore it)."""
    if EDITABLE_TEXT not in node.interfaces:
        return False
    try:
        if not await a11y.set_text(node.ref, text):
            return False
        if node.role == "password text":
            return True
        after = await a11y.element(node.ref)
    except (AccessibilityUnavailable, RuntimeError, TimeoutError):
        return False
    return clean(text) == clean(after.text)  # exactly: « Essai » is in the « aEssai » left before


FOCUS_WAIT_S = 1.0


async def _type_with_keyboard(a11y: Accessibility, node: Node, text: str, reading: Reading) -> None:
    """Type the text in the field: only once its window is in front and the field has the focus
    (keys go wherever the focus is). Raises ToolError saying which step failed."""
    what = f"{node.role} « {clean(node.name) or clean(node.text)[:60]} »"
    if not keyboard.available():
        raise ToolError(f"{what} n'accepte pas l'écriture directe, et aucun clavier virtuel n'existe")
    if not await _bring_to_front(reading):
        raise ToolError(
            f"la fenêtre « {reading.title} » n'a pas pu passer au premier plan : "
            f"rien n'a été tapé dans {what}"
        )
    try:
        field = await _focus(a11y, node)
        if field is None:
            raise ToolError(f"{what} n'a pas pris le focus (ni en le sélectionnant, ni en cliquant dessus) : "
                            "rien n'a été tapé")  # fmt: skip
        if field.text and not await _select_all(a11y, field):  # typing replaces what it holds
            await asyncio.to_thread(keyboard.press, "ctrl+a")
        await asyncio.to_thread(keyboard.type_text, text)
    except ToolError:
        raise
    except Exception as exc:
        log.warning("Typing in %s failed", what, exc_info=True)
        raise ToolError(f"saisie au clavier dans {what} impossible : {exc}") from exc


async def _focus(a11y: Accessibility, node: Node) -> Node | None:
    """Give the field the focus and wait for it; a click when asking is not enough."""
    attempts = [lambda: a11y.grab_focus(node.ref)]
    index = _default_action(node.actions) if ACTION in node.interfaces else None
    if index is not None:
        attempts.append(lambda: a11y.do_action(node.ref, index))
    for attempt in attempts:
        try:
            await attempt()
        except (RuntimeError, TimeoutError) as exc:
            log.info("Focusing %s: %s", node.ref, exc)
            continue
        deadline = asyncio.get_running_loop().time() + FOCUS_WAIT_S
        while True:
            await asyncio.sleep(0.1)
            field = await a11y.element(node.ref)
            if field.has(FOCUSED):
                return field
            if asyncio.get_running_loop().time() > deadline:
                break
    return None


async def _select_all(a11y: Accessibility, field: Node) -> bool:
    try:
        return await a11y.select_text(field.ref, len(field.text))
    except (AccessibilityUnavailable, RuntimeError, TimeoutError):
        return False


async def _bring_to_front(reading: Reading) -> bool:
    """Put the window read in front, and check it is: keys go to the window in front. Found by
    its id, its title may have changed since (« ● fichier.txt » once modified)."""
    windows = _compositor_windows() or []
    window = next((w for w in windows if reading.window_id and w.id == reading.window_id), None)
    window = window or next((w for w in windows if _same_title(w.title, reading.title)), None)
    if window is None:
        return False
    if not window.active:
        try:
            activate(window.id)
        except (WindowsUnavailable, OSError):
            return False
        await asyncio.sleep(0.2)
        window = next((w for w in _compositor_windows() or [] if w.id == window.id), None)
    return window is not None and window.active


def _window_ids() -> set[str] | None:
    windows = _compositor_windows()
    return None if windows is None else {w.id for w in windows}


async def _observe(a11y: Accessibility, before: Reading, window_ids: set[str] | None) -> str:
    """What the action changed on screen: a window it opened (absent before the action: the
    user may have switched windows meanwhile), else the changes in the window acted on."""
    await asyncio.sleep(SETTLE_S)
    for attempt in range(2):
        windows = _compositor_windows() or []
        opened = [w for w in windows if window_ids is not None and w.id not in window_ids]
        if opened:
            return await _new_window(a11y, next((w for w in opened if w.active), opened[0]), windows)
        try:
            root = await a11y.tree(before.ref)
            deadline = time.monotonic() + LOAD_WAIT_S
            while root is not None and _loading(root) and time.monotonic() < deadline:
                await asyncio.sleep(LOAD_POLL_S)  # a browser loading the page: its result is wanted
                root = await a11y.tree(before.ref)
        except Exception:
            root = None
        if root is None or not root.role or not root.children:  # gone (a dialog closed)
            active = next((w for w in windows if w.active), None)
            front = f" Au premier plan : « {active.title} » ({_app_label(active)})." if active else ""
            return f"La fenêtre « {before.title} » s'est fermée.{front}"
        title = clean(root.name)
        whole = _whole(root, before.numbers)
        diff = changes(before.text, whole)
        if diff == "" and attempt == 0:
            await asyncio.sleep(SLOW_SETTLE_S)  # a page may still be loading
            continue
        global last_read
        last_read = Reading(
            before.ref,
            before.app,
            title or before.title,
            whole,
            before.numbers,
            before.part,
            before.window_id,
        )
        _seen(before.window_id, title)
        renamed = f" Nouveau titre : « {title} »." if title and title != before.title else ""
        if _loading(root):
            renamed += (
                " La page charge encore ou se construit (aucun bouton ni lien encore) : la relire dans "
                "un instant avec read_window avant de conclure."
            )
        if diff is None:  # a new page: its first part
            hide = desktop_settings().hide_background_tabs
            first = render(root, max_chars=MAX_CHARS, numbers=before.numbers, hide_background_tabs=hide,
                           controls_only=_controls_only(root))  # fmt: skip
            return f"La fenêtre a changé.{renamed}\n{first.text}"
        if diff == "":
            return f"Aucun changement visible dans la fenêtre.{renamed}"
        return f"Changements dans la fenêtre :{renamed}\n{diff}"
    return "Aucun changement visible dans la fenêtre."


async def _new_window(
    a11y: Accessibility, window: Window, windows: list[Window], head: str = "Nouvelle fenêtre au premier plan"
) -> str:
    head = f"{head} : « {window.title} » ({_app_label(window)})."
    found = _published(window, await a11y.windows(), windows)
    if found is None or _never_read(found.app, window.title):
        return head + " Son contenu n'est pas lisible."
    rendered = _remember(found.ref, found.app, window.title, await a11y.tree(found.ref), window_id=window.id)
    return f"{head}\n{rendered.text}"


@_masked
async def press_keys(
    keys: Annotated[str, Field(description="Touches, ex. « Entrée », « ctrl+s », « Tab Tab », « Échap »")],
    window: Annotated[
        str | None, Field(description="Fenêtre à mettre d'abord au premier plan ; si absent, celle qui y est")
    ] = None,
    ctx: Context = None,
) -> str:
    """Appuyer sur des touches du clavier dans la fenêtre au premier plan (raccourcis, validation)."""
    target = None
    if window:
        focus_window(window)
        windows = _compositor_windows() or []
        target = _pick(windows, window)
    await asyncio.sleep(0.3)  # the confirmation window has just closed: the focus comes back
    windows = _compositor_windows()
    active = next((w for w in windows or [] if w.active), None)
    if target is not None and (active is None or active.id != target.id):
        raise ToolError(f"la fenêtre « {target.title} » n'est pas au premier plan : touches non envoyées")
    await _check_keys(keys, active, ctx)
    before = _window_ids()
    try:
        await asyncio.to_thread(keyboard.press, keys)
    except keyboard.KeyNameError as exc:
        raise ToolError(str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise ToolError(f"touches non envoyées : {exc}") from exc
    done = f"Touches « {keys} » envoyées" + (f" à « {active.title} »." if active else ".")
    reading = last_read
    if reading is None or not desktop_settings().read_windows:
        return done
    if active is not None and reading.window_id is not None and reading.window_id != active.id:
        # keys sent to another window than the one read last (an unreadable editor after a
        # page of another request): that page's fate is not this action's (« … s'est fermée »
        # was repeated after each key, 15 December 2026)
        return done
    try:
        async with Accessibility() as a11y:
            return f"{done}\n{await _observe(a11y, reading, before)}"
    except AccessibilityUnavailable:
        return done


@_masked
async def type_text(
    text: Annotated[str, Field(description="Texte à taper tel quel")],
    window: Annotated[
        str | None, Field(description="Fenêtre à mettre d'abord au premier plan ; si absent, celle qui y est")
    ] = None,
) -> str:
    """Taper du texte au clavier dans la fenêtre au premier plan, là où est le curseur : « écris … » \
dans un document neuf, un champ déjà sélectionné, un terminal. Pour changer un passage précis \
d'un document lu, act (remplacer, inserer)."""
    if not text:
        raise ToolError("aucun texte à taper")
    target = None
    if window:
        focus_window(window)
        target = _pick(_compositor_windows() or [], window)
    await asyncio.sleep(0.3)  # the confirmation window has just closed: the focus comes back
    active = next((w for w in _compositor_windows() or [] if w.active), None)
    if target is not None and (active is None or active.id != target.id):
        raise ToolError(f"la fenêtre « {target.title} » n'est pas au premier plan : rien n'a été tapé")
    try:
        await asyncio.to_thread(keyboard.type_text, text)
    except (RuntimeError, OSError) as exc:
        raise ToolError(f"texte non tapé : {exc}") from exc
    where = f" dans « {active.title} »" if active else ""
    return f"Texte tapé{where} ({len(text)} caractères)."


# --- numbers on the screen --------------------------------------------------------------------

NUMBERS_S = 60.0  # shown at most
FOLLOW_S = 0.5  # between two looks at the window: gone or scrolled, its numbers would lie
MAX_FOLLOWED = 30  # elements looked at each time
# Numbers just taken off can still be said: the user was speaking (« clique 12 ») or answering a
# confirmation. The element is designated, not its place: a click cannot fall on another one.
STILL_VALID_S = 10.0


@dataclass
class ShownNumbers:
    """The numbers on the window in front."""

    ref: Ref
    app: str
    title: str
    window_id: str
    frame: badges.Box
    badges: dict[int, badges.Badge]
    overlay: badges.Overlay
    hidden_at: float | None = None
    follower: asyncio.Task | None = None

    def hide(self) -> None:
        self.overlay.hide()
        if self.hidden_at is None:
            self.hidden_at = time.monotonic()


shown_numbers: ShownNumbers | None = None


def _placed_windows() -> list[Window]:
    """The open windows and where they are on the screen."""
    try:
        return wayland.list_windows(placed=True)
    except (WindowsUnavailable, OSError) as exc:
        log.debug("No window list: %s", exc)
        return []


@_masked
async def show_numbers() -> str:
    """Afficher un numéro sur chaque élément cliquable de la fenêtre au premier plan, pour que \
l'utilisateur désigne ce qu'il voit : il dira « clique 12 ». Seulement s'il le demande (« montre \
les numéros ») : pour agir toi-même, read_window et act."""
    global shown_numbers
    if shown_numbers is not None:
        shown_numbers.hide()
        shown_numbers = None
    windows = await asyncio.to_thread(_placed_windows)
    try:
        async with Accessibility() as a11y:
            title, app, _active, ref, window_id = _target(windows, await a11y.windows(), None)
            if _never_read(app, title):
                raise ToolError(f"action dans « {title} » interdite par la configuration")
            frame = next((w.frame for w in windows if w.id == window_id), None)
            if frame is None:
                raise ToolError(
                    "le bureau ne dit pas où est la fenêtre : sous GNOME, il faut l'extension Window Calls "
                    "(configuration d'Orapheo, onglet Bureau)"
                )
            root = await a11y.tree(ref)
            if _size(root) <= 2:  # Chromium, Electron: the tree is built on the first reading
                await asyncio.sleep(LAZY_WAIT_S)
                root = await a11y.tree(ref)
            found = await badges.badges_of(a11y, root, frame)
    except AccessibilityUnavailable as exc:
        raise ToolError(f"lecture des fenêtres indisponible : {exc}") from exc
    if not found:
        raise ToolError(f"rien à numéroter dans la fenêtre « {title} » : aucun élément cliquable trouvé")
    overlay = badges.Overlay()
    try:
        await overlay.show(found)
    except badges.OverlayUnavailable as exc:
        raise ToolError(f"numéros non affichés : {exc}") from exc
    shown = ShownNumbers(ref, app, title, window_id or "", frame, {b.number: b for b in found}, overlay)
    shown.follower = asyncio.create_task(_follow_numbers(shown))
    shown_numbers = shown
    return f"{len(found)} numéros affichés."


async def _follow_numbers(shown: ShownNumbers) -> None:
    """Take the numbers off as soon as they no longer say the truth."""
    step = max(len(shown.badges) // MAX_FOLLOWED, 1)
    refs = [b.node.ref for b in list(shown.badges.values())[::step]]
    until = time.monotonic() + NUMBERS_S
    try:
        async with Accessibility() as a11y:
            before = [await a11y.extents(ref) for ref in refs]
            while time.monotonic() < until and shown.hidden_at is None:
                await asyncio.sleep(FOLLOW_S)
                windows = await asyncio.to_thread(_placed_windows)
                front = next((w for w in windows if w.active), None)
                if front is None or front.id != shown.window_id or front.frame != shown.frame:
                    break
                if await badges.moved(a11y, refs, before):
                    break
    except Exception:  # no longer known: better no number than a wrong one
        log.debug("Numbers no longer followed", exc_info=True)
    finally:
        shown.hide()


def hide_numbers() -> str:
    """Enlever les numéros affichés par show_numbers."""
    global shown_numbers
    if shown_numbers is None or shown_numbers.hidden_at is not None:
        return "Aucun numéro affiché."
    shown_numbers.hide()
    shown_numbers = None
    return "Numéros enlevés."


@_masked
async def click_number(
    number: Annotated[int, Field(description="Numéro dit par l'utilisateur, affiché par show_numbers")],
    action: Annotated[
        Literal["cliquer", "ouvrir"],
        Field(description="cliquer (dans un champ : y mettre le curseur) ; ouvrir, comme un double-clic"),
    ] = "cliquer",
    ctx: Context = None,
) -> str:
    """Cliquer sur l'élément portant ce numéro à l'écran, quand l'utilisateur le dit (« clique 12 »). \
Ces numéros ne sont pas ceux de read_window. Pour écrire ensuite dans un champ : type_text."""
    shown, agreed = shown_numbers, bool(_confirmed(ctx))
    late = shown is not None and shown.hidden_at is not None and not agreed
    if shown is None or (late and time.monotonic() - shown.hidden_at > STILL_VALID_S):
        raise ToolError(
            "aucun numéro affiché à l'écran : l'utilisateur doit d'abord dire « montre les numéros »"
        )
    badge = shown.badges.get(number)
    if badge is None:
        raise ToolError(f"pas de numéro {number} à l'écran : ils vont de 1 à {len(shown.badges)}")
    try:
        async with Accessibility() as a11y:
            try:
                node = await a11y.element(badge.node.ref)
            except (AccessibilityUnavailable, RuntimeError, TimeoutError):
                node = None
            if node is None or (node.role, clean(node.name)) != (badge.node.role, clean(badge.node.name)):
                shown.hide()
                raise ToolError(f"l'élément {number} a changé : montrer à nouveau les numéros")
            reading = Reading(shown.ref, shown.app, shown.title, "", Numbers(), window_id=shown.window_id)
            if problem := await _undoable_problem(a11y, node, reading, ctx):
                raise ToolError(problem)
            shown.hide()
            await _click_or_focus(a11y, node, action, reading)
    except AccessibilityUnavailable as exc:
        raise ToolError(f"action impossible : {exc}") from exc
    return f"{'Ouvert' if action == 'ouvrir' else 'Cliqué sur'} le numéro {number}."


async def _click_or_focus(a11y: Accessibility, node: Node, action: str, reading: Reading) -> None:
    """A field takes the cursor (its own action often means Enter), and so does what has no
    action (Qt's list items). Neither the name nor the content is said: the result is kept in the
    recent exchanges, sent to the model later, and the user did not ask for a reading."""
    has_action = ACTION in node.interfaces and _default_action(node.actions) is not None
    if action == "ouvrir" or (has_action and not badges.editable(node)):
        await _do(a11y, node, action, None, False, reading)
        return
    await _bring_to_front(reading)
    if await _focus(a11y, node) is None:
        raise ToolError("cet élément n'a pas réagi")


# --- selection and clipboard ------------------------------------------------------------------

MAX_SELECTION = 20000  # characters given to the model
EMBEDDED = "\ufffc"  # stands for a child element (link…) in its parent's text


@dataclass
class Selection:
    """The selection last read: replace_selection types over it, once checked unchanged."""

    text: str
    title: str
    app: str
    window_id: str | None
    ref: Ref | None = None  # the field holding it, when it is a single one (accessibility)
    start: int = 0
    end: int = 0
    editable: bool | None = None  # None: unknown (window not readable)


last_selection: Selection | None = None


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _norm(text: str) -> str:
    return " ".join(text.replace(EMBEDDED, " ").split()).casefold()


def _clip(text: str, limit: int = MAX_SELECTION) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[texte coupé : {len(text)} caractères, seuls les {limit} premiers sont donnés]"


async def _selection_of(a11y: Accessibility, node: Node) -> tuple[int, int, str] | None:
    try:
        return await a11y.selection(node.ref)
    except (AccessibilityUnavailable, RuntimeError, TimeoutError):
        return None


async def _selected_in(a11y: Accessibility, root: Node) -> list[tuple[Node, int, int, str]]:
    """The elements holding selected text, in reading order. A selection over several
    paragraphs or a link is held by each of them and by their container: the outermost kept."""
    nodes = [n for n in _walk(root) if TEXT in n.interfaces and (n is root or n.shown)]
    found = await asyncio.gather(*(_selection_of(a11y, n) for n in nodes))
    hits = {n.ref: (n, *f) for n, f in zip(nodes, found, strict=True) if f}
    kept: list[tuple[Node, int, int, str]] = []

    def visit(node: Node) -> None:
        if node.ref in hits:
            kept.append(hits[node.ref])
            return
        for child in node.children:
            visit(child)

    visit(root)
    return kept


def _consistent(primary: str, hits: list[tuple[Node, int, int, str]]) -> bool:
    """The desktop's selection is the one found in the window (its own text, without the
    links and paragraphs the window gives apart)."""
    whole = _norm(primary)
    for _node, _start, _end, text in hits:
        piece = max(text.split(EMBEDDED), key=len)
        if _norm(piece)[:40] not in whole:
            return False
    return bool(whole)


def _holders(primary: str, root: Node) -> list[Node] | None:
    """The elements showing the desktop's selection (an application that does not say what is
    selected); None if the window does not show it: an old selection made elsewhere."""
    first = _norm(next((line for line in primary.splitlines() if line.strip()), ""))[:60]
    if not first:
        return None
    holders = [n for n in _walk(root) if first in _norm(n.text)]
    if holders:
        return holders
    shown = _norm(" ".join(f"{n.name} {n.text}" for n in _walk(root)))
    return [] if first in shown else None


def _editable(node: Node) -> bool:
    return EDITABLE_TEXT in node.interfaces or node.has(EDITABLE)


def _primary() -> str | None:
    if clipboard.WINDOWS or not clipboard.available():  # no primary selection on Windows
        return None
    try:
        content = clipboard.read(primary=True)
    except clipboard.ClipboardUnavailable as exc:
        log.debug("No primary selection: %s", exc)
        return None
    return content.text if content.kind == "text" else None


async def _read_selection() -> tuple[Selection | None, str]:
    """The text selected in the window in front: through accessibility (where it is, whether
    it can be changed), else the desktop's primary selection. Returns (selection, window title)."""
    windows = _compositor_windows()
    front = next((w for w in windows or [] if w.active), None)
    title = front.title if front else ""
    app = _app_label(front) if front else ""
    if front and _never_read(app, front.app_id, title):
        raise ToolError(f"sélection de « {title} » non lue : programme exclu par la configuration ({app})")
    hits: list[tuple[Node, int, int, str]] = []
    root: Node | None = None
    if desktop_settings().read_windows:
        try:
            async with Accessibility() as a11y:
                published = await a11y.windows()
                if front is not None:
                    found = _published(front, published, windows or [])
                else:
                    active = [p for p in published if p.active]
                    found = active[0] if len(active) == 1 else None
                if found is not None:
                    if _never_read(found.app, found.title):
                        raise ToolError(
                            f"sélection de « {found.title} » non lue : programme exclu par la configuration"
                        )
                    app, title = found.app, title or found.title
                    root = await a11y.tree(found.ref)
                    if _size(root) <= 2:  # Chromium, Electron: built on the first reading
                        await asyncio.sleep(LAZY_WAIT_S)
                        root = await a11y.tree(found.ref)
                    if _size(root) <= 1:
                        root = None
                    else:
                        hits = await _selected_in(a11y, root)
        except AccessibilityUnavailable as exc:
            log.debug("Selection without accessibility: %s", exc)
    primary = _primary()
    window_id = front.id if front else None
    if len(hits) == 1:
        node, start, end, text = hits[0]
        if EMBEDDED in text:  # a link inside: the desktop's selection has its text
            text = primary if primary and _consistent(primary, hits) else text.replace(EMBEDDED, "")
        editable = _editable(node)
        return Selection(
            text, title, app, window_id, node.ref if editable else None, start, end, editable
        ), title
    if hits:
        joined = "\n".join(text.replace(EMBEDDED, "") for _n, _s, _e, text in hits)
        text = primary if primary and _consistent(primary, hits) else joined
        return Selection(text, title, app, window_id, editable=all(_editable(n) for n, *_ in hits)), title
    if primary and primary.strip():
        if root is None:
            return Selection(primary, title, app, window_id), title
        holders = _holders(primary, root)
        if holders is not None:
            editable = bool(holders) and any(_editable(n) for n in holders)
            return Selection(primary, title, app, window_id, editable=editable), title
    return None, title


@server.tool(annotations=READ_ONLY)
@_masked
async def get_selection() -> str:
    """Lire le texte sélectionné par l'utilisateur dans la fenêtre au premier plan, pour \
« résume ça », « traduis la sélection », « envoie ce texte à … ». Un résultat long (traduction, \
texte reformulé) se propose plutôt que se lit : le taper à la place de la sélection \
(replace_selection) ou le copier (copy_to_clipboard), selon le choix de l'utilisateur."""
    global last_selection
    selection, title = await _read_selection()
    if selection is None:
        where = f" dans « {title} »" if title else ""
        raise ToolError(f"aucun texte sélectionné{where} : demander à l'utilisateur de le sélectionner")
    last_selection = selection
    if selection.editable:
        note = "dans un texte modifiable : replace_selection peut le remplacer"
    elif selection.editable is False:
        note = "dans un texte non modifiable"
    else:
        note = ("fenêtre non lisible : sélection du bureau, peut-être plus ancienne si rien n'est "
                "sélectionné dans cette fenêtre")  # fmt: skip
    where = f" dans « {selection.title} » ({selection.app})" if selection.title else ""
    return f"Texte sélectionné{where}, {note} :\n{_clip(selection.text)}"


TYPED_CHECK_S = 0.5


@_masked
async def replace_selection(
    text: Annotated[str, Field(description="Le texte qui remplace la sélection")],
) -> str:
    """Remplacer le texte sélectionné, lu avec get_selection, par un autre texte (traduction, \
correction, reformulation), dans la même fenêtre. Seulement si l'utilisateur le demande."""
    selection = last_selection
    if selection is None:
        raise ToolError("aucune sélection lue : la lire d'abord avec get_selection")
    if selection.editable is False:
        raise ToolError("la sélection n'est pas dans un texte modifiable (page web…) : rien n'a été tapé")
    if not text:
        raise ToolError("texte de remplacement vide")
    reading = Reading(selection.ref or ("", ""), selection.app, selection.title, "", Numbers(),
                      window_id=selection.window_id)  # fmt: skip
    where = f"dans « {selection.title} »"
    if selection.ref is not None:  # a single field: changed through accessibility if it accepts
        try:
            async with Accessibility() as a11y:
                node = await a11y.element(selection.ref)
                start, end = selection.start, selection.end
                if node.text[start:end].replace(EMBEDDED, "") != selection.text.replace(EMBEDDED, ""):
                    raise ToolError(
                        f"le texte a changé {where} depuis la lecture de la sélection : la relire"
                    )
                expected = node.text[:start] + text + node.text[end:]
                if await _edit_directly(a11y, node, start, end, text, expected):
                    return f"Sélection remplacée {where}."
                await _edit_with_keyboard(a11y, node, start, end, text, reading)
                if not await _edited(a11y, node, node.text, start, end, text):
                    raise ToolError(
                        f"sélection tapée au clavier {where}, mais le résultat n'est pas celui attendu"
                    )
                return f"Sélection remplacée {where} (au clavier)."
        except (AccessibilityUnavailable, RuntimeError, TimeoutError) as exc:
            raise ToolError(f"sélection non remplacée : {exc}") from exc
    # Several paragraphs, or a window that cannot be read: typed over the selection, once the
    # window is in front and the selection is still the one read.
    if not keyboard.available():
        raise ToolError("aucun clavier virtuel pour taper le texte")
    if not await _bring_to_front(reading):
        raise ToolError(
            f"la fenêtre « {selection.title} » n'a pas pu passer au premier plan : rien n'a été tapé"
        )
    current, _title = await _read_selection()
    if (
        current is None
        or current.window_id != selection.window_id
        or _norm(current.text) != _norm(selection.text)
    ):
        raise ToolError(f"la sélection a changé {where} : rien n'a été tapé ; la relire avec get_selection")
    try:
        await asyncio.to_thread(keyboard.type_text, text)
    except Exception as exc:
        raise ToolError(f"texte non tapé : {exc}") from exc
    if selection.editable is None:
        return f"Texte tapé à la place de la sélection {where} (fenêtre non lisible : résultat non vérifié)."
    await asyncio.sleep(TYPED_CHECK_S)
    if await _shows(selection, text):
        return f"Sélection remplacée {where} (au clavier)."
    return f"Texte tapé {where}, mais il n'apparaît pas dans la fenêtre : la relire pour vérifier."


async def _shows(selection: Selection, text: str) -> bool:
    """The typed text is in the window (its first line)."""
    first = _norm(next((line for line in text.splitlines() if line.strip()), ""))[:60]
    try:
        async with Accessibility() as a11y:
            published = await a11y.windows()
            windows = _compositor_windows() or []
            window = next((w for w in windows if w.id == selection.window_id), None)
            found = _published(window, published, windows) if window else None
            if found is None:
                return False
            root = await a11y.tree(found.ref)
    except (AccessibilityUnavailable, RuntimeError, TimeoutError):
        return False
    return first in _norm(" ".join(f"{n.name} {n.text}" for n in _walk(root)))


@server.tool(annotations=READ_ONLY)
@_masked
def get_clipboard() -> str:
    """Lire le texte du presse-papiers (ce que l'utilisateur a copié), ou les fichiers copiés."""
    try:
        content = clipboard.read()
    except clipboard.ClipboardUnavailable as exc:
        raise ToolError(f"presse-papiers illisible : {exc}") from exc
    if content.kind == "secret":
        raise ToolError("le presse-papiers contient un mot de passe, marqué par le gestionnaire : non lu")
    if content.kind == "empty":
        return "Le presse-papiers est vide."
    if content.kind == "files":
        listed = "\n".join(f"- {path}" for path in content.files[:50])
        more = f"\n(et {len(content.files) - 50} autres)" if len(content.files) > 50 else ""
        return f"Fichiers copiés ({len(content.files)}) :\n{listed}{more}"
    if content.kind == "image":
        return "Le presse-papiers contient une image, pas de texte."
    if content.kind == "other":
        return f"Le presse-papiers ne contient pas de texte ({', '.join(content.types[:3])})."
    return f"Texte du presse-papiers :\n{_clip(content.text)}"


@server.tool(annotations=OPENS)
def copy_to_clipboard(
    text: Annotated[str, Field(description="Le texte à copier")],
) -> str:
    """Mettre un texte dans le presse-papiers (remplace ce qui y était), pour que l'utilisateur \
le colle où il veut."""
    if not text:
        raise ToolError("texte à copier vide")
    try:
        clipboard.copy(text)
    except clipboard.ClipboardUnavailable as exc:
        raise ToolError(f"presse-papiers inaccessible : {exc}") from exc
    return f"Texte copié dans le presse-papiers ({len(text)} caractères)."


if desktop_settings().read_windows:  # otherwise not offered to the model at all
    server.tool(annotations=READ_ONLY)(read_window)
    server.tool(annotations=DESTRUCTIVE)(act)
    if sys.platform == "linux":  # not tried on Windows yet
        server.tool(annotations=OPENS)(show_numbers)
        server.tool(annotations=OPENS)(hide_numbers)
        server.tool(annotations=DESTRUCTIVE)(click_number)
if keyboard.available():
    server.tool(annotations=DESTRUCTIVE)(press_keys)
    server.tool(annotations=DESTRUCTIVE)(type_text)
    server.tool(annotations=DESTRUCTIVE)(replace_selection)


if __name__ == "__main__":
    if desktop_settings().read_windows and sys.platform != "win32":
        _enable_accessibility()
    server.run()
