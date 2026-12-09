"""Mail tools: find a contact's address, open a message ready to be written (never sent here),
list the messages received (Thunderbird's copy on this computer: no password, see mailstore.py).

Addresses are dictated badly (« olivier point ravart gmail point com »): the model gives a
name, looked up in the user's address books (Thunderbird). The message opens in the mail
application chosen for mail (Thunderbird, recommended); sending stays a separate action, on
the window's « Envoyer » button, confirmed by the user.
"""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from aivoicecontrol import mailstore
from aivoicecontrol.contacts import EMAIL, Contact, all_contacts, find_contacts, thunderbird_profile
from aivoicecontrol.mcp_servers import apps
from aivoicecontrol.mcp_servers._common import OPENS, READ_ONLY, REMARK, desktop_settings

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


@server.tool(annotations=OPENS)
def compose_email(
    to: Annotated[
        list[str], Field(description="Destinataires : noms (cherchés dans les contacts) ou adresses")
    ],
    subject: Annotated[str, Field(description="Objet")] = "",
    body: Annotated[str, Field(description="Texte du message")] = "",
    cc: Annotated[list[str] | None, Field(description="Copie : noms ou adresses")] = None,
) -> str:
    """Ouvrir un nouveau message prêt à envoyer dans l'application de messagerie, rempli \
(destinataires, objet, texte). Le message n'est PAS envoyé : l'utilisateur relit, ou demande \
l'envoi (bouton « Envoyer » de la fenêtre avec act)."""
    if not to:
        raise ToolError("aucun destinataire")
    contacts = None

    def address(recipient: str) -> str:
        nonlocal contacts
        if not EMAIL.fullmatch(recipient.strip()) and contacts is None:
            contacts = all_contacts()
        return resolve(recipient, contacts or [])

    recipients = [address(r) for r in to]
    copies = [address(r) for r in cc or []]
    query = [f"subject={quote(subject)}"] if subject else []
    query += [f"body={quote(body)}"] if body else []
    query += [f"cc={quote(','.join(copies))}"] if copies else []
    url = f"mailto:{quote(','.join(recipients), safe='@,')}" + ("?" + "&".join(query) if query else "")

    app = apps.generic_app("messagerie", apps.installed_apps(), desktop_settings().apps)
    if app is None:
        raise ToolError("aucune application de messagerie installée (recommandée : Thunderbird)")
    before = apps._window_ids()
    apps.launch_with(app, url)
    seen = apps._observe_launch(app, before)
    return f"Message ouvert dans {app.name} pour {', '.join(recipients)}, non envoyé.{seen}"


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
