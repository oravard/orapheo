"""The desktop when a request is said, given to the model with it: « ferme ça », « enregistre »,
« résume cette page » or « réponds-lui » are understood without asking for the window list.

Only the program and the title of the window in front, as the compositor knows them (no delay,
no accessibility reading): the title is sent to the model's provider, with the same protections
as a window read (user and machine names hidden), and only the program for those of
``[desktop] never_read``. The window's content is never joined: ``read_window`` reads it.
"""

from __future__ import annotations

from aivoicecontrol.desktop.wayland import Window
from aivoicecontrol.userdirs import mask_private, normalize

MAX_TITLE_CHARS = 200

FRONT_RULE = (
    "« ça », « cette page », « ce document », « ce mail », « enregistre », « ferme-la » désignent "
    "le plus souvent cette fenêtre ; une demande sans rapport avec elle se traite sans en tenir compte."
)


def never_read(window: Window, programs: list[str]) -> bool:
    folded = normalize(f"{window.label} {window.app_id} {window.title}")
    return any(normalize(p) in folded for p in programs if p.strip())


def describe_front(window: Window | None, programs: list[str]) -> str:
    """The line given to the model: « Fenêtre au premier plan : firefox « Météo — Mozilla
    Firefox » ». ``programs``: those never read, whose title is left out."""
    if window is None:
        return "Fenêtre au premier plan : aucune (le bureau)."
    if never_read(window, programs):
        return f"Fenêtre au premier plan : {window.label} (titre non transmis)."
    title = " ".join(mask_private(window.title).split())
    if len(title) > MAX_TITLE_CHARS:
        title = title[:MAX_TITLE_CHARS].rstrip() + " […]"
    named = f" « {title} »" if title else ""
    return f"Fenêtre au premier plan : {window.label}{named}."
