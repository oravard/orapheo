"""Mail tools: find a contact's address, open a message ready to be written, send a message
(a new one, or the one open in a writing window), list and read the messages received
(Thunderbird's copy on this computer: no password, see mailstore.py), open the reply to one.

With ``[desktop] gmail`` (an account's address), the same tools work with Gmail in the
browser instead (gmailweb.py): no password either, the browser keeps the account signed in.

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
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from aivoicecontrol import gmailweb, mailstore
from aivoicecontrol.agent.tools import REQUEST_META
from aivoicecontrol.appdirs import runtime_dir
from aivoicecontrol.contacts import EMAIL, Contact, all_contacts, find_contacts, thunderbird_profile
from aivoicecontrol.desktop import keys as keyboard
from aivoicecontrol.desktop import wayland
from aivoicecontrol.documents import free_name
from aivoicecontrol.mcp_servers import apps
from aivoicecontrol.mcp_servers._common import CREATES, OPENS, READ_ONLY, REMARK, desktop_settings
from aivoicecontrol.mcp_servers.files import modifiable
from aivoicecontrol.userdirs import display_path, mask_private, normalize, resolve_user_path, user_dirs

server = MCPServer("mail", log_level="WARNING")  # expected tool errors are not logged

MAX_LISTED = 30
SURE = 0.95  # a name matching one contact this well is used without asking…
MARGIN = 0.08  # …unless another one comes this close (« Ravard »: two people of the family)


def _gmail() -> gmailweb.Gmail | None:
    """Gmail in the browser, when the settings name its account; None: Thunderbird."""
    account = desktop_settings().gmail.strip()
    if not account:
        return None
    if not EMAIL.fullmatch(account):
        raise ToolError(f"adresse du compte Gmail invalide dans les réglages : « {account} »")
    if not sys.platform.startswith("linux"):
        raise ToolError("le mail avec Gmail dans le navigateur n'est pas encore possible sous Windows")
    if os.environ.get("AIVC_LANGUAGE", "fr") != "fr":  # its page is read by its French labels
        raise ToolError(
            "le mail avec Gmail dans le navigateur n'est pas encore possible dans cette langue : seulement "
            "en français pour l'instant (l'application de messagerie, Thunderbird, marche)"
        )
    return gmailweb.Gmail(account)


def _run(coroutine):
    """A coroutine run from a tool written without async (run by the server in a thread)."""
    return asyncio.run(coroutine)


def _scheduled(ctx: Context | None) -> bool:
    """A call replayed by a scheduled task (no request of the user behind it)."""
    try:
        meta = ctx.request_context.meta if ctx is not None else None
    except (AttributeError, ValueError):
        return False
    return not (meta or {}).get(REQUEST_META)


async def _gmail_address(gmail: gmailweb.Gmail, recipient: str) -> str:
    if EMAIL.fullmatch(recipient.strip()):
        return recipient.strip()
    if "@" in recipient:
        return resolve(recipient, [])  # the error for a badly heard address
    return resolve(recipient, await gmailweb.find_contacts_page(gmail, recipient))


@server.tool(annotations=READ_ONLY)
def find_contact(name: Annotated[str, Field(description="Nom de la personne, même approximatif")]) -> str:
    """Chercher l'adresse e-mail d'une personne dans les contacts de l'utilisateur (carnets \
d'adresses de Thunderbird, ou Google Contacts avec Gmail). À utiliser au lieu d'une adresse dictée."""
    name = name.strip()
    if len(name) < 2:
        raise ToolError("nom trop court")
    if (gmail := _gmail()) is not None:
        listed = _run(gmailweb.find_contacts_page(gmail, name))
        ranked = [c for _, c in find_contacts(name, listed)] or listed
        if not ranked:
            raise ToolError(f"aucun contact ne correspond à « {name} » dans Google Contacts")
        return "Contacts trouvés (Google Contacts) :\n" + "\n".join(f"- {c}" for c in ranked)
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
    folder = runtime_dir() / "mail"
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
    app = _mail_app()
    if app is None:
        raise ToolError("aucune application de messagerie installée (recommandée : Thunderbird)")
    thunderbird = _is_thunderbird(app)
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


def _mail_app() -> apps.App | None:
    """The mail application: the one chosen in the settings, else Thunderbird when installed
    (sending and replying need it; Windows has no recommendation), else the system's."""
    installed, choices = apps.installed_apps(), desktop_settings().apps
    app = apps.generic_app("messagerie", installed, choices)
    if choices.get("mail") or (app is not None and _is_thunderbird(app)):
        return app
    return next((a for a in installed if _is_thunderbird(a)), app)


def _is_thunderbird(app: apps.App) -> bool:
    return "thunderbird" in app.id.lower() or normalize(app.name) == "thunderbird"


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
    if (gmail := _gmail()) is not None:
        return _run(_gmail_compose(gmail, to, subject, body, cc, attachments))[1]
    draft = _open_draft(to, subject, body, cc, attachments)
    seen = f" Fenêtre « {draft.window.title} » ouverte." if draft.window else ""
    who = ", ".join(draft.recipients)
    return f"Message ouvert dans {draft.app.name} pour {who}{_joined(draft.files)}, non envoyé.{seen}"


async def _gmail_compose(
    gmail: gmailweb.Gmail,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None,
    attachments: list[str] | None,
) -> tuple[gmailweb.Draft, str]:
    if not to:
        raise ToolError("aucun destinataire")
    files = _attachments(attachments)
    recipients = [await _gmail_address(gmail, r) for r in to]
    copies = [await _gmail_address(gmail, r) for r in cc or []]
    draft = await gmailweb.new_message(gmail, recipients, copies, subject, body, files)
    who = ", ".join(recipients)
    return draft, (
        f"Message ouvert dans Gmail (onglet « Nouveau message ») pour {who}{_joined(files)}, non envoyé ; "
        "le curseur est dans le texte."
    )


@server.tool(annotations=SENDS)
async def send_email(
    to: Recipients, subject: Subject, body: Body, cc: Copies = None, attachments: Attachments = None
) -> str:
    """Envoyer un message (Thunderbird, ou Gmail selon les réglages) : il est écrit, envoyé, puis \
confirmé. Pour « envoie … par mail à … ». Les fichiers à joindre doivent exister (chemins). \
Un message déjà ouvert (texte dicté dedans) : send_open_email."""
    if (gmail := _gmail()) is not None:
        draft, _ = await _gmail_compose(gmail, to, subject, body, cc, attachments)
        problem = await gmailweb.send(gmail, draft.place, None)
        if problem:
            raise ToolError(f"{problem} ; le message reste ouvert dans Gmail")
        files = _attachments(attachments)
        return (
            f"Message « {subject} » envoyé avec Gmail{_joined(files)} : Gmail a confirmé « Message envoyé »."
        )
    since = datetime.now()
    draft = await asyncio.to_thread(_open_draft, to, subject, body, cc, attachments)
    if not _is_thunderbird(draft.app):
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
(destinataires, objet, pièces jointes et texte déjà dedans, par exemple dicté avec dictate). Avec \
Gmail : le nouveau message ou la réponse en cours dans Gmail."""
    if (gmail := _gmail()) is not None:
        return await _gmail_send_open(gmail, window)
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


async def _gmail_send_open(gmail: gmailweb.Gmail, wanted: str | None) -> str:
    open_ = await gmailweb.drafts(gmail)
    if not open_:
        raise ToolError(
            "aucun message en cours de rédaction dans Gmail (compose_email ou reply_email d'abord)"
        )

    def label(place: gmailweb.Place, compose) -> str:
        return compose.name or gmailweb.page_title(place.title, gmail.account)

    if wanted and wanted.strip():
        key = _spaced(wanted)
        named = [(p, c) for p, c in open_ if key in _spaced(label(p, c))]
        if not named:
            titles = "; ".join(f"« {label(p, c)} »" for p, c in open_)
            raise ToolError(f"aucun message en cours nommé « {wanted} » dans Gmail ; en cours : {titles}")
        open_ = named
    if len(open_) > 1:
        shown = [(p, c) for p, c in open_ if p.shown]
        open_ = shown if len(shown) == 1 else open_
    if len(open_) > 1:
        titles = "; ".join(f"« {label(p, c)} »" for p, c in open_)
        raise ToolError(f"plusieurs messages en cours dans Gmail : {titles}. Dire lequel (window).")
    place, compose = open_[0]
    problem = await gmailweb.send(gmail, place, compose.name or None)
    if problem:
        raise ToolError(problem)
    await gmailweb.back_home(gmail)
    return f"Message « {label(place, compose)} » envoyé avec Gmail : Gmail a confirmé « Message envoyé »."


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


def _front(windows: list[wayland.Window]) -> wayland.Window | None:
    """The window in front. On Windows asked apart: a dialog (« envoyer maintenant ? ») belongs
    to its window and is not in the list."""
    if os.name == "nt":
        return wayland.front_window()
    return next((w for w in windows if w.active), None)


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
        front = _front(windows)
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
    ctx: Context = None,
) -> str:
    """Messages reçus (date, expéditeur, objet), d'après Thunderbird sur cet ordinateur (ou Gmail \
dans le navigateur, selon les réglages) : « ai-je des mails ? », « qui m'a écrit ? ». Pour être \
prévenu des nouveaux messages, schedule_tool avec unread_only=true et report=new. Pour lire un \
message : read_email."""
    if (gmail := _gmail()) is not None:
        return _gmail_list(gmail, unread_only, folder, count, _scheduled(ctx))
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


def _gmail_list(
    gmail: gmailweb.Gmail, unread_only: bool, folder: str | None, count: int, scheduled: bool
) -> str:
    """With Gmail. A scheduled call (a watch, every minute) never takes the screen: Gmail's tab
    read as it is, the inbox's lines when it shows them, else the unread count only."""
    inbox = gmailweb.find_folder(folder, []) == gmailweb.INBOX
    if scheduled:
        if not inbox:
            raise ToolError("avec Gmail, seule la boîte de réception se surveille (sans prendre l'écran)")
        unread, listed, tree = _run(gmailweb.watch_rows(gmail))
        where = gmailweb.INBOX.label
        if listed is None:
            if unread_only:
                if not unread:
                    return f"Aucun message non lu ({where})."
                return f"Messages non lus ({where}) :\n- {unread} message(s) non lu(s)"
            raise ToolError(
                "l'onglet de Gmail n'affiche pas la boîte de réception : liste illisible sans l'afficher"
            )
        chosen_rows = [r for r in listed if r.unread] if unread_only else listed
    else:
        chosen, chosen_rows, tree = _run(_listed_then_home(gmail, folder, unread_only))
        where = chosen.label
    own = _gmail_own(gmail, tree)
    shown = chosen_rows[: min(count, MAX_LISTED)]
    if not shown:
        return f"Aucun message {'non lu' if unread_only else 'reçu'} ({where})."
    kind = "non lus " if unread_only else ""
    lines = [f"Messages {kind}les plus récents ({where}, Gmail) :"]
    lines += [r.line(unread_mark=not unread_only) for r in shown]
    return _private("\n".join(lines), own)


async def _listed_then_home(gmail: gmailweb.Gmail, folder: str | None, unread_only: bool):
    listed = await gmailweb.list_rows(gmail, folder, unread_only)
    await gmailweb.back_home(gmail)
    return listed


def _gmail_own(gmail: gmailweb.Gmail, tree) -> list[mailstore.Person]:
    identity = gmailweb.own_identity(tree)
    name = identity[0] if identity else ""
    return [mailstore.Person(name, gmail.account)]


# --- one message: read it, reply to it ---------------------------------------------------------

MAX_TEXT = 12_000  # characters of a message's text given to the model
SENDER_SCORE = 0.8  # a sender's name this close to the one asked for is that person


Sender = Annotated[
    str | None, Field(description="Expéditeur : nom de la personne (même approximatif) ou adresse")
]
SubjectWords = Annotated[str | None, Field(description="Mots de l'objet du message")]
FolderName = Annotated[
    str | None, Field(description="Dossier de messagerie ; par défaut la boîte de réception")
]
Rank = Annotated[int, Field(description="1 : le plus récent qui correspond, 2 : celui d'avant…", ge=1)]


@dataclass
class Found:
    message: mailstore.Message
    who: str  # the sender as said to the model: a name, never the user's own


def _sender_addresses(wanted: str, contacts: list[Contact]) -> dict[str, str]:
    """Addresses of the contacts called ``wanted`` → the name they have there."""
    found = find_contacts(wanted, contacts, limit=10)
    if not found:
        return {}
    best = found[0][0]
    return {c.email.lower(): c.name for s, c in found if s >= max(SENDER_SCORE, best - MARGIN)}


def _is_sender(message: mailstore.Message, wanted: str, addresses: dict[str, str]) -> bool:
    if message.address in addresses or wanted.strip().lower() == message.address:
        return True
    local = re.sub(r"[._-]+", " ", message.address.split("@")[0])
    return max(apps.score(wanted, message.sender), 0.95 * apps.score(wanted, local)) >= SENDER_SCORE


def _own(profile: Path | None) -> list[mailstore.Person]:
    return mailstore.identities(profile) if profile else []


def _who(message: mailstore.Message, addresses: dict[str, str], own: list[mailstore.Person]) -> str:
    """The sender named as the user calls them: the contact asked for, « vous-même » for the
    user's own address (the user's name never goes to the model), else the name written."""
    if addresses.get(message.address):
        return addresses[message.address]
    if any(p.address == message.address for p in own):
        return "vous-même (votre propre adresse)"
    return message.sender


def find_message(
    sender: str | None, subject: str | None, folder: str | None, unread_only: bool = False, rank: int = 1
) -> Found:
    """The message meant: the most recent one (or the rank-th) of the folder matching the sender
    and the subject words."""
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
    asked = []
    addresses: dict[str, str] = {}
    if sender and sender.strip():
        addresses = _sender_addresses(sender, all_contacts())
        messages = [m for m in messages if _is_sender(m, sender, addresses)]
        asked.append(f"de « {sender} »")
    if subject and subject.strip():
        words = normalize(subject).split()
        messages = [m for m in messages if all(w in normalize(m.subject) for w in words)]
        asked.append(f"dont l'objet contient « {subject} »")
    if unread_only:
        messages = [m for m in messages if m.unread]
        asked.append("non lu")
    if len(messages) < rank:
        what = " ".join(asked) or "reçu"
        hint = "" if not sender else " (vérifier le nom avec list_emails ou find_contact)"
        raise ToolError(f"aucun message {what} ({where}){' à ce rang' if messages else ''}{hint}")
    message = messages[rank - 1]
    return Found(message, _who(message, addresses, _own(profile)))


def _day(date: datetime) -> str:
    return f"{date.day}/{date.month}/{date.year} à {date:%H:%M}"


def _people_line(people: list[mailstore.Person], own: list[mailstore.Person]) -> str:
    """Recipients by their names (addresses only for the nameless); the user said « vous »."""
    mine = {p.address for p in own}
    names = ["vous" if p.address in mine else (p.name or p.address) for p in people]
    return ", ".join(dict.fromkeys(names))


def _private(text: str, own: list[mailstore.Person]) -> str:
    """The user's name and addresses hidden (« l'utilisateur », « votre adresse »)."""
    for person in own:
        if person.address:
            text = re.sub(re.escape(person.address), "votre adresse", text, flags=re.IGNORECASE)
        if len(person.name) >= 3:
            text = re.sub(
                rf"(?<!\w){re.escape(person.name)}(?!\w)", "l'utilisateur", text, flags=re.IGNORECASE
            )
    return mask_private(text)


@server.tool(annotations=READ_ONLY)
def read_email(
    sender: Sender = None,
    subject: SubjectWords = None,
    folder: FolderName = None,
    unread_only: Annotated[bool, Field(description="true : parmi les messages non lus seulement")] = False,
    rank: Rank = 1,
) -> str:
    """Lire un message reçu en entier (expéditeur, objet, date, texte, pièces jointes), d'après \
la copie de Thunderbird sur cet ordinateur, sans rien ouvrir (ou Gmail dans le navigateur) : \
« lis le dernier mail de Paul », « résume le mail sur la réunion ». Par défaut le plus récent \
qui correspond. Y répondre : reply_email (mêmes critères). Avec Gmail : la conversation \
s'affiche (non lue, elle le reste)."""
    if (gmail := _gmail()) is not None:
        return _run(_gmail_read(gmail, sender, subject, folder, unread_only, rank))
    found = find_message(sender, subject, folder, unread_only, rank)
    message = found.message
    try:
        text = mailstore.parse_message(mailstore.message_source(message))
    except mailstore.NotStored as exc:
        raise ToolError(
            f"texte du message « {message.subject} » ({_day(message.date)}) illisible : {exc} ; "
            "l'ouvrir dans Thunderbird puis read_window"
        ) from exc
    except OSError as exc:
        raise ToolError(f"copie locale du message illisible : {exc}") from exc
    own = _own(thunderbird_profile())
    lines = [
        f"Message de {found.who}, reçu le {_day(message.date)}{' (non lu)' if message.unread else ''}",
        f"Objet : {text.subject or message.subject}",
    ]
    if not own or any(p.address not in {o.address for o in own} for p in text.to + text.cc):
        lines.append(f"À : {_people_line(text.to, own)}")
        if text.cc:
            lines.append(f"Copie : {_people_line(text.cc, own)}")
    if text.attachments:
        lines.append(f"Pièces jointes : {', '.join(text.attachments)}")
    body = text.text
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT] + f"\n[… texte coupé : {len(text.text)} caractères en tout]"
    lines += ["", body or "(aucun texte : seulement des images ou des pièces jointes)"]
    return _private("\n".join(lines), own)


EARLIER_CHARS = 400  # of each earlier message of a Gmail conversation


async def _gmail_read(
    gmail: gmailweb.Gmail,
    sender: str | None,
    subject: str | None,
    folder: str | None,
    unread_only: bool,
    rank: int,
) -> str:
    row, shown = await gmailweb.open_conversation(gmail, sender, subject, folder, unread_only, rank)
    found = gmailweb.messages(shown.tree)
    if not found:
        raise ToolError("conversation ouverte dans Gmail, mais ses messages sont illisibles : read_window")
    last = found[-1]
    own = _gmail_own(gmail, shown.tree)
    title = gmailweb.page_title(shown.place.title, gmail.account)
    who = f"{last.sender} <{last.address}>" if last.address else last.sender
    lines = [
        f"Message de {who}, reçu {last.when or '?'}"
        + (" (non lu, maintenant marqué lu)" if row.unread else "")
    ]
    if row.unread and await gmailweb.keep_unread(gmail, shown):
        lines[0] = lines[0].replace("maintenant marqué lu", "laissé non lu")
    await gmailweb.back_home(gmail)
    lines.append(f"Objet : {title}")
    if len(found) > 1:
        lines.append(f"Conversation de {len(found)} messages ; les précédents :")
        for m in found[:-1]:
            text = " ".join(m.text.split())
            text = text[:EARLIER_CHARS] + ("…" if len(text) > EARLIER_CHARS else "")
            lines.append(f"- {m.sender}, {m.when} : {text}")
    if row.attachments:
        lines.append(f"Pièces jointes : {', '.join(row.attachments)}")
    body = last.text
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT] + f"\n[… texte coupé : {len(last.text)} caractères en tout]"
    lines += ["", body or "(aucun texte : seulement des images ou des pièces jointes)"]
    return _private("\n".join(lines), own)


AttachmentNames = Annotated[
    list[str] | None, Field(description="Noms des pièces jointes à enregistrer ; par défaut toutes")
]
Destination = Annotated[
    str | None, Field(description="Dossier où les enregistrer (~/Documents/…) ; par défaut Téléchargements")
]


@server.tool(annotations=CREATES)
def save_attachment(
    sender: Sender = None,
    subject: SubjectWords = None,
    folder: FolderName = None,
    unread_only: Annotated[bool, Field(description="true : parmi les messages non lus seulement")] = False,
    rank: Rank = 1,
    names: AttachmentNames = None,
    destination: Destination = None,
) -> str:
    """Enregistrer les pièces jointes d'un message reçu dans un dossier (message choisi comme \
read_email) : « enregistre la pièce jointe du mail de Paul dans Documents ». Ne remplace jamais \
un fichier : un nom déjà pris est numéroté. Ensuite, pour l'ouvrir : open_path avec le chemin \
donné."""
    target = _attachment_folder(destination)
    if (gmail := _gmail()) is not None:
        saved = _run(_gmail_save(gmail, sender, subject, folder, unread_only, rank, names, target))
    else:
        saved = _thunderbird_save(sender, subject, folder, unread_only, rank, names, target)
    return "Enregistré :\n" + "\n".join(f"- {display_path(p)}" for p in saved)


def _attachment_folder(destination: str | None) -> Path:
    if destination and destination.strip():
        folder = resolve_user_path(destination)
    else:
        download = user_dirs().get("DOWNLOAD")
        folder = Path.home() / download if download else Path.home()
    if not folder.is_dir():
        raise ToolError(
            f"dossier introuvable : {display_path(folder)} (create_folder d'abord s'il est nouveau, "
            "sinon demander à l'utilisateur)"
        )
    if folder.resolve() != Path.home().resolve():
        modifiable(folder)
    return folder


def _chosen(available: list[str], names: list[str] | None) -> list[str]:
    """The attachments asked for (by their names, even partly given), all by default."""
    if not available:
        raise ToolError("ce message n'a pas de pièce jointe")
    if not names:
        return available
    chosen = []
    for wanted in names:
        key = normalize(Path(wanted.strip()).name)
        matching = [a for a in available if normalize(a) == key] or [
            a for a in available if key and key in normalize(a)
        ]
        if not matching:
            raise ToolError(f"aucune pièce jointe « {wanted} » ; ce message a : {', '.join(available)}")
        chosen += [m for m in matching if m not in chosen]
    return chosen


def _safe_name(name: str) -> str:
    """A file name from a message, made harmless (no folder, nothing hidden)."""
    bare = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip().lstrip(".")
    return bare or "piece-jointe"


def _thunderbird_save(
    sender: str | None,
    subject: str | None,
    folder: str | None,
    unread_only: bool,
    rank: int,
    names: list[str] | None,
    target: Path,
) -> list[Path]:
    """From Thunderbird's copy on this computer: nothing opened, the message left as it was."""
    message = find_message(sender, subject, folder, unread_only, rank).message
    try:
        files = mailstore.attachment_files(mailstore.message_source(message))
    except mailstore.NotStored as exc:
        raise ToolError(
            f"message « {message.subject} » illisible : {exc} ; l'ouvrir dans Thunderbird"
        ) from exc
    except OSError as exc:
        raise ToolError(f"copie locale du message illisible : {exc}") from exc
    wanted = set(_chosen([name for name, _ in files], names))
    saved = []
    for name, content in files:
        if name not in wanted:
            continue
        path = Path(_safe_name(name))
        dest = free_name(target, path.stem, path.suffix)
        dest.write_bytes(content)
        saved.append(dest)
    return saved


async def _gmail_save(
    gmail: gmailweb.Gmail,
    sender: str | None,
    subject: str | None,
    folder: str | None,
    unread_only: bool,
    rank: int,
    names: list[str] | None,
    target: Path,
) -> list[Path]:
    """Downloaded by the browser (its « Télécharger » buttons), then put in ``target``."""
    row, shown = await gmailweb.open_conversation(gmail, sender, subject, folder, unread_only, rank)
    home = Path.home()
    download = user_dirs().get("DOWNLOAD")
    where = [home / download] if download else []
    wider = [home / d for d in user_dirs().values()] + [home]
    saved = []
    try:
        shown = await gmailweb.expand_all(gmail, shown)
        buttons = gmailweb.attachment_buttons(shown.tree)
        for name in _chosen(list(buttons), names):
            file = await gmailweb.download(buttons[name], name, [*where, target], wider)
            if file.parent.resolve() != target.resolve():
                dest = free_name(target, Path(name).stem, Path(name).suffix)
                shutil.move(file, dest)
                file = dest
            saved.append(file)
    finally:
        if row.unread:
            await gmailweb.keep_unread(gmail, shown)
        await gmailweb.back_home(gmail)
    return saved


REPLY_KEYS = {False: "ctrl+r", True: "ctrl+shift+r"}
SHOWN_WAIT_S = 20.0  # Thunderbird started if needed, the message shown in a tab
# The answer's writing window: 3.5 s as a rule, but once it came after more than 16 s (the model,
# told it had not opened, clicked « Répondre »: two answers open)
REPLY_WAIT_S = 25.0


def _subject_key(subject: str) -> str:
    """What the window of the message shows of its subject, without « Re: », « TR: »…"""
    bare = re.sub(r"^\s*((re|tr|fwd?|aw|wg)\s*:\s*)+", "", subject, flags=re.IGNORECASE)
    return _spaced(bare)[:40].strip()


def _reply_windows(key: str, windows: list[wayland.Window]) -> list[wayland.Window]:
    """The writing windows answering the message whose subject is ``key`` (« Re: … »)."""
    found = []
    for w in windows:
        if not is_compose_window(w):
            continue
        subject = draft_subject(w.title.replace("\u00a0", " "))
        if re.match(r"\s*re\s*:", subject, re.IGNORECASE) and _subject_key(subject) == key:
            found.append(w)
    return found


def _wait_reply(key: str, before: set[str]) -> tuple[wayland.Window | None, wayland.Window | None]:
    """(the new answer's window, or None; another new window seen meanwhile, or None)."""
    end = time.monotonic() + REPLY_WAIT_S
    other = None
    while time.monotonic() < end:
        time.sleep(0.25)
        with contextlib.suppress(wayland.WindowsUnavailable, OSError):
            new = [w for w in wayland.list_windows() if w.id not in before]
            if replies := _reply_windows(key, new):
                return next((w for w in replies if w.active), replies[0]), other
            other = next((w for w in new if w.title.strip()), other)
    return None, other


async def _shown_message(key: str, before: set[str] | None) -> wayland.Window:
    """The Thunderbird window in front showing the message (its subject in the title)."""
    end = time.monotonic() + SHOWN_WAIT_S
    front = None
    while time.monotonic() < end:
        await asyncio.sleep(0.5)
        try:
            windows = await asyncio.to_thread(wayland.list_windows)
        except (wayland.WindowsUnavailable, OSError) as exc:
            raise ToolError(f"fenêtres illisibles : {exc}") from exc
        front = await asyncio.to_thread(_front, windows)
        if front is None or "thunderbird" not in front.app_id.lower():
            continue
        if key in _spaced(front.title) and not is_compose_window(front):
            return front
        if before is not None and front.id not in before and not front.title.strip():
            break  # a nameless new window: Thunderbird's « message not found » box
    seen = f" (au premier plan : « {front.title} »)" if front is not None else ""
    raise ToolError(f"Thunderbird n'a pas affiché le message{seen} : réponse non ouverte")


@server.tool(annotations=OPENS)
async def reply_email(
    sender: Sender = None,
    subject: SubjectWords = None,
    folder: FolderName = None,
    rank: Rank = 1,
    reply_all: Annotated[bool, Field(description="true : répondre à tous (destinataires et copies)")] = False,
) -> str:
    """Ouvrir la réponse à un message reçu dans Thunderbird (ou Gmail) (fenêtre de rédaction « Re: … » \
avec le destinataire et le message cité), sans l'envoyer : le curseur est dans le texte. Mêmes \
critères que read_email. Ensuite : dictate (réponse dictée) ou type_text (texte donné par \
l'utilisateur), puis send_open_email si l'envoi est demandé. Avec Gmail : la réponse s'ouvre \
sous la conversation, dans Gmail."""
    if (gmail := _gmail()) is not None:
        row, shown = await gmailweb.open_conversation(gmail, sender, subject, folder, False, rank)
        await gmailweb.reply(gmail, shown, reply_all)
        everyone = " à tous" if reply_all else ""
        return _private(
            f"Réponse{everyone} au message « {row.subject} » ({row.senders}) ouverte dans Gmail, sous la "
            "conversation, non envoyée ; le curseur est dans le texte.",
            _gmail_own(gmail, shown.tree),
        )
    found = await asyncio.to_thread(find_message, sender, subject, folder, False, rank)
    message = found.message
    key = _subject_key(message.subject)
    if not message.message_id or not key or key in ("(sans objet)",):
        raise ToolError(
            "message sans identifiant ou sans objet : impossible de l'ouvrir sûrement ; l'ouvrir dans "
            "Thunderbird (act) puis ctrl+r avec press_keys"
        )
    try:
        open_replies = _reply_windows(key, await asyncio.to_thread(wayland.list_windows))
    except (wayland.WindowsUnavailable, OSError):
        open_replies = []
    if open_replies:  # already answered (a request said twice, a late window): never a second one
        reply = open_replies[0]
        with contextlib.suppress(wayland.WindowsUnavailable, OSError):
            await asyncio.to_thread(wayland.activate, reply.id)
            await asyncio.sleep(0.5)
        front = wayland.front_window()
        if front is None or front.id != reply.id:
            raise ToolError(
                f"une réponse à ce message est déjà ouverte (« {reply.title} ») mais ne passe pas au "
                "premier plan : focus_window, sans en ouvrir une autre"
            )
        return (
            f"Une réponse au message de {found.who} « {message.subject} » était déjà ouverte : fenêtre "
            f"« {reply.title} » reprise (aucune autre ouverte), au premier plan, non envoyée ; elle peut "
            "déjà contenir du texte : read_window pour le voir avant d'écrire."
        )
    app = _mail_app()
    if app is None or not _is_thunderbird(app):
        app = next((a for a in apps.installed_apps() if _is_thunderbird(a)), None)
    if app is None:
        raise ToolError("Thunderbird n'est pas installé : réponse impossible")
    before = apps._window_ids()
    apps.launch_args(app, [f"mid:{message.message_id}"])
    shown = await _shown_message(key, before)
    try:
        front = wayland.front_window()
        if front is None or front.id != shown.id:  # the keys would go elsewhere
            raise ToolError("la fenêtre du message n'est plus au premier plan : réponse non ouverte")
        before = {w.id for w in wayland.list_windows()}
        await asyncio.to_thread(keyboard.press, REPLY_KEYS[reply_all])
    except (wayland.WindowsUnavailable, OSError, RuntimeError) as exc:
        raise ToolError(f"réponse impossible : {exc}") from exc
    compose, other = await asyncio.to_thread(_wait_reply, key, before)
    if compose is None:
        seen = f" (nouvelle fenêtre « {other.title} »)" if other is not None else ""
        raise ToolError(
            f"la fenêtre de réponse n'est pas apparue après {REPLY_WAIT_S:.0f} s{seen} ; Thunderbird peut "
            "encore l'ouvrir : NE PAS cliquer « Répondre » ni refaire ctrl+r (deux réponses) ; vérifier "
            "avec list_windows (« Rédaction : Re: … ») ou rappeler reply_email, qui reprend une réponse "
            "déjà ouverte"
        )
    everyone = " à tous" if reply_all else ""
    return (
        f"Réponse{everyone} au message de {found.who} « {message.subject} » ({_day(message.date)}) ouverte : "
        f"fenêtre « {compose.title} », non envoyée ; le curseur est dans le texte (avant ou après la "
        "citation selon les réglages de Thunderbird)."
    )


if __name__ == "__main__":
    server.run()
