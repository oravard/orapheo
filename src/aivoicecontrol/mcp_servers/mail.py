"""Mail tools: find a contact's address, open a message ready to be written, send a message
(a new one, or the one open in a writing window), list the messages received (Thunderbird's
copy on this computer: no password, see mailstore.py).

Addresses are dictated badly (« olivier point ravart gmail point com »): the model gives a
name, looked up in the user's address books (Thunderbird). The message opens in the mail
application chosen for mail (Thunderbird, recommended); sending (Thunderbird only) is a
separate, risky tool, confirmed by the user (or with the plan).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from platformdirs import user_runtime_path
from pydantic import Field

from aivoicecontrol import mailstore
from aivoicecontrol.contacts import EMAIL, Contact, all_contacts, find_contacts, thunderbird_profile
from aivoicecontrol.desktop import keys as keyboard
from aivoicecontrol.desktop import wayland
from aivoicecontrol.mcp_servers import apps
from aivoicecontrol.mcp_servers._common import OPENS, READ_ONLY, REMARK, desktop_settings
from aivoicecontrol.userdirs import display_path, resolve_user_path

server = MCPServer("mail", log_level="WARNING")  # expected tool errors are not logged

MAX_LISTED = 30
SURE = 0.95  # a name matching one contact this well is used without asking…
MARGIN = 0.08  # …unless another one comes this close (« Ravard »: two people of the family)


@server.tool(annotations=READ_ONLY)
def find_contact(name: Annotated[str, Field(description="Nom de la personne, même approximatif")]) -> str:
    """Chercher l'adresse e-mail d'une personne dans les contacts de l'utilisateur (carnets \
d'adresses de Thunderbird). À utiliser au lieu d'une adresse dictée."""
    name = name.strip()
    if len(name) < 2:
        raise ToolError("nom trop court")
    found = find_contacts(name, all_contacts())
    if not found:
        raise ToolError(f"aucun contact ne correspond à « {name} »")
    return "Contacts trouvés :\n" + "\n".join(f"- {c}" for _, c in found)


def resolve(recipient: str, contacts: list[Contact]) -> str:
    """An address as given, or the address of the one contact matching a name."""
    recipient = recipient.strip()
    if EMAIL.fullmatch(recipient):
        return recipient
    if "@" in recipient or re.search(r"\.(com|fr|org|net)$", recipient):
        raise ToolError(
            f"adresse « {recipient} » invalide (sans doute mal transcrite) : donner plutôt le nom de la "
            "personne, cherché dans les contacts"
        )
    found = find_contacts(recipient, contacts)
    if not found:
        raise ToolError(f"aucun contact ne correspond à « {recipient} » : demander l'adresse à l'utilisateur")
    best_score, best = found[0]
    close = [c for s, c in found[1:] if s >= best_score - MARGIN]
    if close or (best_score < SURE and len(found) > 1):
        names = "; ".join(str(c) for _, c in found)
        raise ToolError(f"plusieurs contacts possibles pour « {recipient} » : {names}. Demander lequel.")
    return best.email


Recipients = Annotated[
    list[str], Field(description="Destinataires : noms (cherchés dans les contacts) ou adresses")
]
Subject = Annotated[str, Field(description="Objet")]
Body = Annotated[str, Field(description="Texte du message")]
Copies = Annotated[list[str] | None, Field(description="Copie : noms ou adresses")]
Attachments = Annotated[
    list[str] | None, Field(description="Pièces jointes : chemins des fichiers (~/Documents/x.pdf)")
]
# Sending goes out of the computer: never undone (risky, confirmed as such)
SENDS = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)

COMPOSE_WAIT_S = 10.0  # the writing window opens
SEND_WAIT_S = 25.0  # Thunderbird sends and closes it
SENT_WAIT_S = 3.0  # the message shows in the « sent » folder's index (often much later)
SENDING_TITLES = ("envoi du message", "sending message", "envoi en cours")  # progress window


@dataclass
class Draft:
    recipients: list[str]
    app: apps.App
    window: wayland.Window | None  # the writing window, when the compositor tells
    files: list[Path]


def _attachments(paths: list[str] | None) -> list[Path]:
    files = []
    for path in paths or []:
        target = resolve_user_path(path)
        if not target.is_file():
            raise ToolError(
                f"pièce jointe introuvable : {display_path(target)} (vérifier le chemin avec search_files)"
            )
        files.append(target)
    return files


def _body_file(body: str) -> Path:
    """The text in a file for « -compose message=… »: no quoting problem, any length. Old
    ones are removed (Thunderbird has read them long ago)."""
    folder = user_runtime_path("aivoicecontrol") / "mail"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("body-*.txt"):
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > 600:
                old.unlink()
    path = folder / f"body-{os.getpid()}-{time.monotonic_ns()}.txt"
    path.write_text(body, encoding="utf-8")
    return path


def _quoted(value: str) -> str:
    """A value of « -compose » between single quotes, which it cannot contain."""
    return "'" + value.replace("'", "’") + "'"


def _open_draft(
    to: list[str], subject: str, body: str, cc: list[str] | None, attachments: list[str] | None
) -> Draft:
    if not to:
        raise ToolError("aucun destinataire")
    files = _attachments(attachments)
    contacts = None

    def address(recipient: str) -> str:
        nonlocal contacts
        if not EMAIL.fullmatch(recipient.strip()) and contacts is None:
            contacts = all_contacts()
        return resolve(recipient, contacts or [])

    recipients = [address(r) for r in to]
    copies = [address(r) for r in cc or []]
    app = apps.generic_app("messagerie", apps.installed_apps(), desktop_settings().apps)
    if app is None:
        raise ToolError("aucune application de messagerie installée (recommandée : Thunderbird)")
    thunderbird = "thunderbird" in app.id.lower()
    if files and not thunderbird:
        raise ToolError(f"pièces jointes possibles seulement avec Thunderbird (messagerie : {app.name})")
    before = apps._window_ids()
    if files:  # Thunderbird only: « mailto: » attachments are refused by mail programs
        fields = [f"to={_quoted(','.join(recipients))}"]
        fields += [f"cc={_quoted(','.join(copies))}"] if copies else []
        fields += [f"subject={_quoted(subject)}"] if subject else []
        fields += [f"message={_quoted(str(_body_file(body)))}"] if body else []
        fields += [f"attachment={_quoted(','.join(f.as_uri() for f in files))}"] if files else []
        apps.launch_args(app, ["-compose", ",".join(fields)])
    else:
        query = [f"subject={quote(subject)}"] if subject else []
        query += [f"body={quote(body)}"] if body else []
        query += [f"cc={quote(','.join(copies))}"] if copies else []
        url = f"mailto:{quote(','.join(recipients), safe='@,')}" + ("?" + "&".join(query) if query else "")
        apps.launch_with(app, url)
    return Draft(recipients, app, _new_window(before), files)


def _new_window(before: set[str] | None) -> wayland.Window | None:
    if before is None:
        return None
    end = time.monotonic() + COMPOSE_WAIT_S
    while time.monotonic() < end:
        time.sleep(0.25)
        with contextlib.suppress(wayland.WindowsUnavailable, OSError):
            new = [w for w in wayland.list_windows() if w.id not in before]
            if new:
                return next((w for w in new if w.active), new[0])
    return None


def _joined(files: list[Path]) -> str:
    if not files:
        return ""
    return f", pièce(s) jointe(s) : {', '.join(f.name for f in files)}"


@server.tool(annotations=OPENS)
def compose_email(
    to: Recipients, subject: Subject = "", body: Body = "", cc: Copies = None, attachments: Attachments = None
) -> str:
    """Ouvrir un nouveau message prêt à envoyer dans l'application de messagerie, rempli \
(destinataires, objet, texte, pièces jointes). Le message n'est PAS envoyé : l'utilisateur le \
relit. Quand l'utilisateur demande d'envoyer (« envoie… par mail à… »), utiliser send_email."""
    draft = _open_draft(to, subject, body, cc, attachments)
    seen = f" Fenêtre « {draft.window.title} » ouverte." if draft.window else ""
    who = ", ".join(draft.recipients)
    return f"Message ouvert dans {draft.app.name} pour {who}{_joined(draft.files)}, non envoyé.{seen}"


@server.tool(annotations=SENDS)
async def send_email(
    to: Recipients, subject: Subject, body: Body, cc: Copies = None, attachments: Attachments = None
) -> str:
    """Envoyer un message (Thunderbird) : il est écrit, envoyé, puis retrouvé dans les messages \
envoyés. Pour « envoie … par mail à … ». Les fichiers à joindre doivent exister (chemins). \
Un message déjà ouvert (texte dicté dedans) : send_open_email."""
    since = datetime.now()
    draft = await asyncio.to_thread(_open_draft, to, subject, body, cc, attachments)
    if "thunderbird" not in draft.app.id.lower():
        raise ToolError(
            f"envoi direct possible seulement avec Thunderbird ; message ouvert dans {draft.app.name}, "
            "non envoyé"
        )
    if draft.window is None:
        raise ToolError("la fenêtre de rédaction n'est pas apparue : message non envoyé")
    await asyncio.sleep(1.0 + 0.5 * len(draft.files))  # attachments shown, the window ready
    await _send_window(draft.window)

    def ours(m: mailstore.SentMessage) -> bool:
        return any(r.lower() in m.recipients.lower() for r in draft.recipients)

    return await _confirmed(
        f"Message envoyé à {', '.join(draft.recipients)}{_joined(draft.files)}", since, ours
    )


COMPOSE_TITLES = ("rédaction", "write:", "compose")  # « Rédaction : objet - Thunderbird »


def is_compose_window(window: wayland.Window) -> bool:
    return "thunderbird" in window.app_id.lower() and window.title.lower().startswith(COMPOSE_TITLES)


def draft_subject(title: str) -> str:
    """« Rédaction : Sortie au musée - Thunderbird » → « Sortie au musée »."""
    subject = title.split(":", 1)[1] if ":" in title else title
    return re.sub(r"\s+[-—]\s+(Mozilla )?Thunderbird$", "", subject).strip()


def _spaced(text: str) -> str:
    """For comparing titles: « Rédaction\u00a0: » (French typography) written « Rédaction : »."""
    return " ".join(text.replace("\u00a0", " ").replace("\u202f", " ").split()).lower()


def compose_window(windows: list[wayland.Window], wanted: str | None) -> wayland.Window:
    """The writing window meant: the one named, else the one in front, else the only one."""
    drafts = [w for w in windows if is_compose_window(w)]
    if not drafts:
        raise ToolError(
            "aucun message en cours de rédaction dans Thunderbird (compose_email pour en ouvrir un)"
        )
    titles = "; ".join(f"« {w.title} »" for w in drafts)
    if wanted and wanted.strip():
        key = _spaced(wanted)
        named = [w for w in drafts if key in _spaced(w.title)]
        if len(named) == 1:
            return named[0]
        if not named:
            raise ToolError(f"aucun message en cours de rédaction nommé « {wanted} » ; ouverts : {titles}")
    else:
        named = drafts
    front = next((w for w in named if w.active), None)
    if front is not None:
        return front
    if len(named) == 1:
        return named[0]
    raise ToolError(f"plusieurs messages en cours de rédaction : {titles}. Dire lequel (window).")


@server.tool(annotations=SENDS)
async def send_open_email(
    window: Annotated[
        str | None,
        Field(
            description="Titre (ou objet) de la fenêtre de rédaction ; par défaut celle au premier plan, "
            "ou la seule ouverte"
        ),
    ] = None,
) -> str:
    """Envoyer le message déjà ouvert dans une fenêtre de rédaction de Thunderbird, tel qu'il est \
(destinataires, objet, pièces jointes et texte déjà dedans, par exemple dicté avec dictate)."""
    since = datetime.now()
    try:
        chosen = compose_window(await asyncio.to_thread(wayland.list_windows), window)
    except (wayland.WindowsUnavailable, OSError) as exc:
        raise ToolError(f"fenêtres illisibles : {exc}") from exc
    subject = draft_subject(chosen.title)
    await _send_window(chosen)
    known = subject.lower() not in ("", "(pas de sujet)", "(no subject)")

    def ours(m: mailstore.SentMessage) -> bool:
        return known and m.subject.strip().lower() == subject.lower()

    return await _confirmed(f"Message « {subject} » envoyé", since, ours)


async def _send_window(window: wayland.Window) -> None:
    """Send the message of this writing window (ctrl+Entrée) and wait until Thunderbird has
    closed it. Raises ToolError when it was not sent."""
    try:
        wayland.activate(window.id)
        await asyncio.sleep(0.3)
        front = wayland.front_window()
        if front is None or front.id != window.id:
            raise ToolError("la fenêtre de rédaction ne passe pas au premier plan : message non envoyé")
        await asyncio.to_thread(keyboard.press, "ctrl+Entrée")
        outcome = await _await_sending(window.id)
    except (wayland.WindowsUnavailable, OSError, RuntimeError) as exc:
        raise ToolError(f"envoi impossible : {exc} (message ouvert, non envoyé)") from exc
    if outcome:
        raise ToolError(outcome)


async def _confirmed(done: str, since: datetime, ours) -> str:
    """``done``, with the message found in the « sent » folders when Thunderbird has already
    written it there (its index is often written much later: not waited for long)."""
    profile = thunderbird_profile()
    end = time.monotonic() + SENT_WAIT_S
    while profile is not None and time.monotonic() < end:
        sent = [m for m in mailstore.sent_messages(profile, since) if ours(m)]
        if sent:
            joined = " avec pièce jointe" if sent[0].attachment else ""
            return f"{done} : retrouvé dans les messages envoyés{joined}."
        await asyncio.sleep(1.0)
    return f"{done} (Thunderbird a fermé la fenêtre de rédaction après l'envoi)."


async def _await_sending(compose_id: str) -> str:
    """Wait for Thunderbird to close the writing window (sent); answer its question « envoyer
    maintenant ? » when it asks. Returns what went wrong, or ''."""
    confirmed = False
    end = time.monotonic() + SEND_WAIT_S
    while time.monotonic() < end:
        await asyncio.sleep(0.5)
        windows = wayland.list_windows()
        if not any(w.id == compose_id for w in windows):
            return ""
        front = next((w for w in windows if w.active), None)
        if front is not None and front.id != compose_id and "thunderbird" in front.app_id.lower():
            title = front.title.lower()
            if title.startswith(SENDING_TITLES):  # « Envoi du message - … »: progress, wait
                continue
            if not confirmed and ("envoy" in title or "send" in title or not title):
                await asyncio.to_thread(keyboard.press, "Entrée")  # « Envoyer » is the default button
                confirmed = True
                continue
            return (
                f"Thunderbird pose une question avant d'envoyer : fenêtre « {front.title} » (la lire avec "
                "read_window et y répondre, ou demander à l'utilisateur) ; message pas encore envoyé"
            )
    return "Thunderbird n'a pas fini d'envoyer à temps : vérifier la fenêtre de rédaction (read_window)"


def message_line(message: mailstore.Message, *, unread_mark: bool) -> str:
    """One message per line, nothing in it changing over time (a watch compares the lines):
    an absolute date, never « aujourd'hui »."""
    date = f"{message.date.day}/{message.date.month} {message.date:%H:%M}"
    mark = " (non lu)" if unread_mark and message.unread else ""
    return f"- {date} · {message.sender} · {message.subject}{mark}"


@server.tool(annotations=READ_ONLY)
def list_emails(
    unread_only: Annotated[bool, Field(description="true : seulement les messages non lus")] = False,
    folder: Annotated[
        str | None, Field(description="Dossier de messagerie ; par défaut la boîte de réception")
    ] = None,
    count: Annotated[int, Field(description="Nombre de messages, les plus récents d'abord", ge=1)] = 10,
) -> str:
    """Messages reçus (date, expéditeur, objet), d'après Thunderbird sur cet ordinateur : \
« ai-je des mails ? », « qui m'a écrit ? ». Pour être prévenu des nouveaux messages, \
schedule_tool avec unread_only=true et report=new. Pour lire un message, l'ouvrir dans \
Thunderbird puis read_window."""
    profile = thunderbird_profile()
    if profile is None:
        raise ToolError("Thunderbird n'est pas configuré sur cet ordinateur (aucun profil)")
    available = mailstore.folders(profile)
    chosen = mailstore.find_folders(available, folder)
    if not chosen:
        names = ", ".join(sorted({f.name for f in available if not f.is_inbox}))
        raise ToolError(f"aucun dossier « {folder} ». Dossiers : boîte de réception, {names}")
    messages: list[mailstore.Message] = []
    for f in chosen:
        try:
            messages += mailstore.read_messages(f)
        except (OSError, mailstore.MorkError) as exc:
            raise ToolError(f"dossier « {f.label} » illisible : {exc}") from exc
    messages.sort(key=lambda m: m.date, reverse=True)
    where = ", ".join(sorted({f.label for f in chosen}))
    if unread_only:
        messages = [m for m in messages if m.unread]
    shown = messages[: min(count, MAX_LISTED)]
    kind = "non lus" if unread_only else ""
    if not shown:
        lines = [f"Aucun message {'non lu' if unread_only else 'reçu'} ({where})."]
    else:
        lines = [f"Messages {kind + ' ' if kind else ''}les plus récents ({where}) :"]
        lines += [message_line(m, unread_mark=not unread_only) for m in shown]
    if not mailstore.thunderbird_running():
        when = mailstore.updated_at(chosen)
        since = f" (le {when.day}/{when.month} à {when:%H:%M})" if when else ""
        lines.append(f"{REMARK}Thunderbird est fermé, liste telle qu'il l'a laissée{since}.")
    return "\n".join(lines)


if __name__ == "__main__":
    server.run()
