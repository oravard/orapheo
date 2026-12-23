"""Mail through Gmail in the browser (PLAN 3.19): the mail tools of ``mcp_servers/mail.py`` when
the user's mail is Gmail's web page (``[desktop] gmail``: the account's address).

No password and no key: the browser keeps the account signed in, the assistant reads Gmail's
page through accessibility and acts in it as the user would. Seen with Firefox (December 2026):

- the Gmail tab is read even when another tab is shown (its document stays in the tree, read in
  0.1 s): the unread count and the inbox's lines without showing anything, so a watch never
  takes the screen;
- views are reached by addresses typed in the tab (``#search/…``, ``#label/…``): Gmail changes
  its page at once, without reloading;
- a new message opens filled in a tab of its own (``?view=cm&fs=1&to=…``), which Gmail closes
  once it is sent; leaving such a page with something in it makes Firefox ask « Quitter la
  page ? »: never navigated away;
- files are attached by pasting them (a list of files in the clipboard, Ctrl+V in the text): the
  « Joindre » button opens the desktop's file dialog, unreadable under COSMIC;
- recipients given by name are looked up in Google Contacts (its search page).

The page is read by Gmail's labels and messages, in French or in English (December 2026): the
language of Gmail is the Google account's, not the assistant's, so both are always understood.
Another language of the interface is not.

On Windows (UI Automation, seen with Chrome, December 2026) the page has the same structure under
other role names (``common``), but Chrome only publishes the page of the tab shown: a Gmail tab
behind another one is known by its title alone (``Place.behind``: a watch reads the unread count
there), and shown before anything else is done with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, quote_plus

from mcp.server.mcpserver.exceptions import ToolError

from orapheo.contacts import EMAIL, Contact
from orapheo.desktop import clipboard, wayland
from orapheo.desktop import keys as keyboard
from orapheo.desktop.atspi import (
    ACTION,
    BUSY,
    FOCUSED,
    SELECTED,
    SHOWING,
    TEXT,
    AppWindow,
    Node,
    Ref,
)
from orapheo.desktop.tree import clean
from orapheo.documents import free_name
from orapheo.userdirs import is_hidden, normalize

if sys.platform == "win32":
    from orapheo.desktop.uia import Accessibility
else:
    from orapheo.desktop.atspi import Accessibility

log = logging.getLogger(__name__)

GMAIL = "https://mail.google.com/mail/?authuser={account}"  # (« /u/<address>/ »: « Temporary Error »)
GMAIL_AT = re.compile(r"https://mail\.google\.com/mail/u/(\d+)/")  # a tab's address: the account's number
CONTACTS = "https://contacts.google.com/u/{number}/search/{query}"  # (by address: « 404 »)
LOAD_WAIT_S = 20.0  # a page of Gmail shown (a new tab: Gmail starts, ~5 s)
POLL_S = 0.3
SEND_WAIT_S = 30.0  # « Message envoyé » shown, or the message's tab closed
ATTACH_WAIT_S = 60.0  # the files pasted are uploaded
DOWNLOAD_WAIT_S = 60.0  # an attachment downloaded by the browser
BROWSERS = (
    "firefox", "librewolf", "waterfox", "floorp", "zen", "chromium", "chrome", "brave", "vivaldi", "msedge",
)  # fmt: skip
OBJECT = "￼"  # stands for a child element in an accessible text

LOGIN = (
    "Gmail demande de vous connecter : connectez-vous vous-même dans le navigateur (l'assistant ne "
    "tape jamais de mot de passe), puis redites la demande"
)


# --- reading Gmail's page ----------------------------------------------------------------------


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from walk(child)


WINDOWS_ROLES = {"push button": "button", "grouping": "section", "panel": "section"}


def common(node: Node) -> Node:
    """A page read through UI Automation (Windows) with the role names and the texts AT-SPI
    gives: there a text without children is the element's name, a link's own text its address."""
    if node.ref[0] == "uia":
        for n in walk(node):
            n.role = WINDOWS_ROLES.get(n.role, n.role)
            if n.role == "link" or (not n.children and not n.text and n.role in ("static", "table cell")):
                n.text = n.name
    return node


def _text(node: Node) -> str:
    return clean(node.text.replace(OBJECT, " "))


def _name(node: Node) -> str:
    return clean(node.name)


def leaf_texts(node: Node, skip: Callable[[Node], bool] = lambda n: False) -> list[str]:
    """The texts of the leaves under ``node``, in order (not under the nodes ``skip`` accepts)."""
    if skip(node):
        return []
    if not node.children:
        text = node.text.replace(OBJECT, "").strip()
        return [text] if text else []
    return [t for child in node.children for t in leaf_texts(child, skip)]


MONTHS = {
    "janv": 1, "fevr": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "aout": 8,
    "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
}  # fmt: skip
_CLOCK = r",? (?:at )?(\d{1,2}):(\d{2})(?: ?([ap])\.?m\b\.?)?"
DATE = re.compile(r"(\d{1,2}) ([a-z]+)\.? (\d{4})" + _CLOCK)  # « 14 déc. 2026 20:09 », « 14 Dec 2026, 20:09 »
DATE_US = re.compile(r"([a-z]+)\.? (\d{1,2}), (\d{4})" + _CLOCK)  # « Dec 14, 2026, 8:09 PM »


def parse_date(text: str) -> datetime | None:
    """« lun. 14 déc. 2026 20:09 », « Mon, Dec 14, 2026, 8:09 PM » (the date Gmail gives every
    line of a list) → its datetime."""
    plain = normalize(clean(text)).replace("\u202f", " ")
    if found := DATE.search(plain):
        day, month, year, hour, minute, half = found.groups()
    elif found := DATE_US.search(plain):
        month, day, year, hour, minute, half = found.groups()
    else:
        return None
    number = MONTHS.get(month[:4]) or MONTHS.get(month[:3])
    if number is None:
        return None
    hours = int(hour)
    if half:  # 12-hour clock: 12:05 AM is 00:05, 12:05 PM 12:05
        hours = hours % 12 + (12 if half == "p" else 0)
    try:
        return datetime(int(year), number, int(day), hours, int(minute))
    except ValueError:
        return None


@dataclass
class Row:
    """One conversation of a list (a folder, a search)."""

    unread: bool
    senders: str  # « moi, Olivier (2) »: the people of the conversation, messages counted
    subject: str
    snippet: str
    date: datetime | None
    attachments: list[str] = field(default_factory=list)
    link: Ref | None = None  # clicked to open it

    def line(self, *, unread_mark: bool) -> str:
        """Like Thunderbird's (mail.message_line): nothing changing over time, for the watches."""
        when = f"{self.date.day}/{self.date.month} {self.date:%H:%M}" if self.date else "?"
        joined = " (pièce jointe)" if self.attachments else ""
        mark = " (non lu)" if unread_mark and self.unread else ""
        return f"- {when} · {self.senders} · {self.subject}{joined}{mark}"


COUNTED = re.compile(r"(.*\S) (\d+)")  # « moi, Olivier 2 »: the messages counted (Windows: one text)
SEPARATOR = re.compile(r"\s+-\s+")  # « subject \xa0-\xa0 snippet »


def _listed_subject(subject: str, line: str) -> str:
    """The subject without the folders written before it (« Inbox Security alert »: one text on
    Windows), from the line's whole name, where it stands alone: « unread, Google , Security
    alert , 2:42 PM , … ». As it is when not found there."""
    words = subject.split(" ")
    for i in range(len(words)):
        alone = " ".join(words[i:])
        if alone and f" , {alone} , " in line:
            return alone
    return subject


def rows(document: Node) -> list[Row]:
    """The conversations listed on the page: a table row holding a check box (« non lue, … »),
    the senders' cell, the link « subject - snippet », the files and the date's cell."""
    found = []
    for row in walk(document):
        if row.role != "table row":
            continue
        cells = row.children
        box = next((c for cell in cells for c in cell.children if c.role == "check box"), None)
        at = next((i for i, cell in enumerate(cells) if any(c.role == "link" for c in cell.children)), None)
        if box is None or at is None:
            continue
        cell = cells[at]
        link = next(c for c in cell.children if c.role == "link")
        labels = [_name(n) for n in walk(link) if n.role == "section" and _name(n)]
        text = _name(link) or " ".join(leaf_texts(link))
        parts = SEPARATOR.split(text, maxsplit=1)
        subject, snippet = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
        for label in labels:  # a search's results name the folder first: « Boîte de réception test »
            if subject.startswith(label + " "):
                subject = subject[len(label) :].strip()
        subject = _listed_subject(subject, _name(box))
        senders = ""
        for before in reversed(cells[:at]):
            if any(c.role in ("check box", "button") for c in before.children):
                continue
            pieces = leaf_texts(before)
            if pieces:
                if len(pieces) == 1 and (counted := COUNTED.fullmatch(pieces[0])):
                    pieces = list(counted.groups())
                count = pieces[-1] if len(pieces) > 1 and pieces[-1].isdigit() else ""
                names = ", ".join(p for p in (pieces[:-1] if count else pieces))
                senders = f"{names} ({count})" if count else names
                break
        files = [
            _name(n)
            for c in cell.children
            if c is not link
            for n in walk(c)
            if n.role == "section" and _name(n)
        ]
        date = next((d for c in cells if (d := parse_date(c.name))), None)
        found.append(
            Row(
                unread=normalize(box.name).startswith(("non lu", "unread")),
                senders=senders or "?",
                subject=subject or "(aucun objet)",
                snippet=snippet,
                date=date,
                attachments=files,
                link=link.ref,
            )
        )
    return found


EMPTY = (
    "aucune conversation", "aucun message", "aucun resultat", "aucun brouillon",
    "no conversations", "no messages", "no matches", "no sent messages", "no starred messages", "no results",
    "there are no conversations", "there are no messages",
    "you don't have any", "you don’t have any", "nothing in", "no snoozed", "no important",
)  # fmt: skip


def is_empty_list(document: Node) -> bool:
    """« Aucune conversation avec ce libellé n'a été trouvée. », « Aucun message ne correspond… »,
    « No conversations with this label », « No messages matched your search »…"""
    return any(
        normalize(_name(n) or _text(n)).startswith(EMPTY)
        for n in walk(document)
        if n.role in ("table cell", "section", "static", "paragraph")
    )


INBOX_LINK = re.compile(
    r"^(?:boite de reception(?: (\d+) messages? non lus?)?|inbox(?:,? (\d+) unread(?: messages?)?)?)$"
)


def unread_count(document: Node) -> int | None:
    """Unread messages of the inbox, from the link of the side menu (on every page of Gmail):
    « Boîte de réception 3 messages non lus » (« Inbox 3 unread »), or just « Boîte de
    réception » (« Inbox »): none."""
    for node in walk(document):
        if node.role == "link" and (found := INBOX_LINK.match(normalize(_name(node)))):
            return int(found.group(1) or found.group(2) or 0)
    return None


ACCOUNT = re.compile(r"^(?:compte google|google account):? (.*?)\s*\(([^)]+@[^)]+)\)$", re.IGNORECASE)


def own_identity(document: Node) -> tuple[str, str] | None:
    """(name, address) of the account, from Google's button « Compte Google Name (address) »
    (« Google Account: Name (address) »)."""
    for node in walk(document):
        if node.role == "button" and (found := ACCOUNT.match(_name(node))):
            return found.group(1).strip(), found.group(2).strip().lower()
    return None


LABEL_EXTRAS = re.compile(
    r"(?:\s+(?:contient un menu|has menu|\d+ messages? non lus?|\d+ unread(?: messages?)?))+$", re.IGNORECASE
)


def folder_labels(document: Node) -> list[str]:
    """The folders (labels) of the side menu: « Boîte de réception », « Achats »…"""
    names = []
    for node in walk(document):
        if node.role == "section" and _name(node) in ("Libellés", "Labels"):
            for link in walk(node):
                if link.role == "link":
                    text = " ".join(leaf_texts(link))
                    if not text or text.isdigit():  # (Windows: « Brouillons 1 message non lu » over « 1 »)
                        text = _name(link)
                    text = LABEL_EXTRAS.sub("", text).strip()
                    if text and text not in names:
                        names.append(text)
    return names


@dataclass
class Message:
    sender: str  # name, as Gmail shows it
    address: str  # when Gmail shows it (someone not in the contacts, or the message open)
    when: str  # « 20:06 », « 14 déc. 2026, 18:54 », « 8:06 PM », « Dec 14, 2026, 6:54 PM »
    text: str
    shown: bool  # its whole text (a message Gmail folds shows only its beginning)


TIME = re.compile(r"\d{1,2}:\d{2}")
NOISE = (
    "ce message semble etre en", "traduire en", "afficher le contenu abrege",
    "this message seems to be in", "translate to", "show trimmed content",
)  # fmt: skip


ATTACHED = re.compile(
    r"(une|\d+) pieces? jointes?|•? *analyse par gmail|(one|\d+) attachments?|•? *scanned by gmail"
)


def _noise(text: str) -> bool:
    """Gmail's own words in a message: translation offers, the attachments' block header."""
    plain = " ".join(normalize(text).split())
    return plain.startswith(NOISE) or bool(ATTACHED.fullmatch(plain))


def _not_text(node: Node) -> bool:
    """The parts of a message shown that aren't its text: its header (a table), Gmail's buttons,
    the attachments' previews (their names are listed apart)."""
    return node.role in ("table", "button", "heading", "image") or (
        node.role == "link"
        and normalize(_name(node)).startswith(("previsualiser la piece jointe", "preview attachment"))
    )


DETAILS = ("afficher les details", "show details")
BLOCKS = ("section", "paragraph", "list", "list item", "table", "table row", "table cell", "block quote")


NEW_BLOCK = re.compile(r"[A-ZÀ-ÖØ-Þ©•–]")


def _windows_text(item: Node) -> str:
    """The text of a message shown, read through UI Automation: what follows its header (the part
    holding « Afficher les détails »), its sentences cut in pieces (« ceci est un », « essai »)
    put back together, a line break where the page has one or starts a new block."""
    header = next(
        (
            i
            for i, child in reversed(list(enumerate(item.children)))
            if any(n.role == "button" and normalize(_name(n)) in DETAILS for n in walk(child))
        ),
        -1,
    )
    pieces: list[str] = []

    def visit(node: Node) -> None:
        if _not_text(node) and node.role != "table":  # (a table: the layout of many mails)
            return
        if node.role in ("static", "link") and not node.children:
            piece = node.name.replace(OBJECT, "")
            if piece and not _noise(clean(piece)):
                # two blocks of a laid out mail, nothing between them (« …your account.Check »)
                if pieces and not pieces[-1][-1:].isspace() and NEW_BLOCK.match(piece):
                    pieces.append("\n")
                pieces.append(piece)
            return
        block = node.role in BLOCKS
        if block:
            pieces.append("\n")
        if node.children:
            for child in node.children:
                visit(child)
        elif node.text:
            pieces.append(node.text)
        if block:
            pieces.append("\n")

    for child in item.children[header + 1 :]:
        visit(child)
    lines = [clean(line) for line in "".join(pieces).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


STARRED = ("non suivi", "suivi", "not starred", "starred")  # the star of each message
REPLY = ("Répondre", "Reply")
REPLY_ALL = ("Répondre à tous", "Reply all", "Reply to all")
AGO = re.compile(r"\s*\((?:il y a [^)]*|[^)]* ago)\)")


def _is_message(node: Node) -> bool:
    return node.role == "list item" and any(
        c.role == "check box" and normalize(_name(c)) in STARRED for c in walk(node)
    )


def messages(document: Node) -> list[Message]:
    """The messages of the conversation open, oldest first."""
    found = []
    for item in walk(document):
        if not _is_message(item) or any(_is_message(c) for c in walk(item) if c is not item):
            continue
        heading = next((n for n in walk(item) if n.role == "heading" and _name(n)), None)
        who = (
            _name(heading) if heading else next((_name(c) for c in walk(item) if c.role == "table cell"), "")
        )
        address = EMAIL.search(who)
        sender = clean(who[: address.start()]) if address else who
        dated = [c for c in walk(item) if c.role == "table cell" and TIME.search(_name(c))]
        ids = {id(c) for c in dated}
        when = next(  # the innermost (the one around it also holds « Pièces jointes », « Non suivi »)
            (_name(c) for c in dated if not any(d is not c and id(d) in ids for d in walk(c))), ""
        )
        when = AGO.sub("", when)
        for star in ("Non suivi", "Suivi", "Not starred", "Starred"):
            when = when.replace(star, "")
        when = when.strip()
        shown = any(n.role == "button" and _name(n) in REPLY for n in walk(item))
        if shown and item.ref[0] == "uia":
            texts = [_windows_text(item)]
        elif shown:  # the text: what follows the header (a table: sender, date, buttons, « À moi »)
            texts = leaf_texts(item, skip=_not_text)
        else:  # folded: its first words only, in the last cell
            cells = [c for c in walk(item) if c.role == "table cell" and _name(c)]
            texts = [_name(cells[-1])] if len(cells) > 2 else []
        texts = [t for t in texts if not _noise(t)]
        found.append(
            Message(sender or "?", address.group(0).lower() if address else "", when, "\n".join(texts), shown)
        )
    return found


def reply_button(document: Node, everyone: bool) -> Node | None:
    """« Répondre à tous » (at the bottom, only with several people), else the last message's
    « Répondre » (« Reply all », « Reply »)."""
    buttons = [n for n in walk(document) if n.role == "button" and _name(n) in REPLY + REPLY_ALL]
    if everyone and (all_ := [b for b in buttons if _name(b) in REPLY_ALL]):
        return all_[-1]
    if everyone:
        return None
    replies = [b for b in buttons if _name(b) in REPLY]
    return replies[-1] if replies else None


def contacts(document: Node) -> list[Contact]:
    """Google Contacts' results: a button named as the person (and a check box so named), then
    a button named with the address."""
    people = {_name(n) for n in walk(document) if n.role == "check box" and _name(n)}
    found, current = [], ""
    for node in walk(document):
        if node.role != "button":
            continue
        name = _name(node)
        if name in people:
            current = name
        elif current and EMAIL.fullmatch(name):
            found.append(Contact(current, name.lower()))
    return list(dict.fromkeys(found))


BODY = ("Corps du message", "Message Body", "Message body")
SEND = ("Envoyer", "Send")


@dataclass
class Compose:
    node: Node  # the smallest part holding its text field and its « Envoyer » button
    name: str  # its subject, as Gmail names the part around it (« Re: Sortie au musée »)


NAMING_ROLES = ("landmark", "dialog", "region", "form", "section")


def composes(document: Node) -> list[Compose]:
    """The messages being written on the page (a new one, an answer under its conversation):
    the smallest parts holding both a « Corps du message » field and an « Envoyer » button
    (« Message Body », « Send »)."""
    found: list[Compose] = []

    def holds(node: Node) -> bool:
        names = [(n.role, _name(n)) for n in walk(node)]
        return any(r in ("entry", "text") and n in BODY for r, n in names) and any(
            r == "button" and n.startswith(SEND) for r, n in names
        )

    def visit(node: Node, named: str) -> None:
        if node.role in NAMING_ROLES and _name(node):
            named = _name(node)
        inner = [c for c in node.children if holds(c)]
        if not inner and holds(node):
            found.append(Compose(node, named))
            return
        for child in inner:
            visit(child, named)

    visit(document, "")
    return found


def body_field(compose: Compose) -> Node | None:
    return next((n for n in walk(compose.node) if n.role in ("entry", "text") and _name(n) in BODY), None)


def has_text(document: Node, *wanted: str) -> bool:
    folded = [normalize(w) for w in wanted]
    return any(
        any(w in normalize(f"{_name(n)} {_text(n)}") for w in folded)
        for n in walk(document)
        if n.role in ("section", "alert", "static", "paragraph", "table cell", "dialog", "label")
    )


# --- folders ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Folder:
    label: str  # as said to the user
    fragment: str  # of the address: « inbox », « label/Achats »
    search: str  # Gmail's search operator: « in:inbox », « label:achats »
    titles: tuple[str, ...]  # the page's title starts so (French, English)


SYSTEM_FOLDERS = (
    (("boite de reception", "reception", "inbox", "boite", "courrier entrant", "in box"),
     Folder("boîte de réception", "inbox", "in:inbox", ("Boîte de réception", "Inbox"))),
    (("messages envoyes", "envoyes", "sent", "envoi", "elements envoyes", "sent mail", "sent messages",
      "sent items", "outbox"),
     Folder("messages envoyés", "sent", "in:sent", ("Messages envoyés", "Sent Mail", "Sent"))),
    (("brouillons", "brouillon", "drafts", "draft"),
     Folder("brouillons", "drafts", "in:drafts", ("Brouillons", "Drafts"))),
    (("messages suivis", "suivis", "favoris", "etoiles", "starred", "starred messages", "favorites"),
     Folder("messages suivis", "starred", "is:starred", ("Messages suivis", "Starred"))),
    (("en attente", "snoozed"), Folder("en attente", "snoozed", "in:snoozed", ("En attente", "Snoozed"))),
    (("importants", "important"), Folder("importants", "imp", "is:important", ("Important",))),
    (("tous les messages", "tous", "all mail", "archives", "all messages", "archive", "all"),
     Folder("tous les messages", "all", "", ("Tous les messages", "All Mail"))),
    (("spam", "spams", "indesirables", "courrier indesirable", "junk", "junk mail"),
     Folder("spam", "spam", "in:spam", ("Spam",))),
    (("corbeille", "trash", "supprimes", "bin", "deleted", "deleted items"),
     Folder("corbeille", "trash", "in:trash", ("Corbeille", "Trash", "Bin"))),
)  # fmt: skip
INBOX = SYSTEM_FOLDERS[0][1]


def find_folder(wanted: str | None, labels: list[str]) -> Folder | None:
    """The folder meant: one of Gmail's own, else a label of the side menu."""
    if not wanted or not wanted.strip():
        return INBOX
    key = normalize(clean(wanted)).strip(" «»\"'")
    key = re.sub(r"^(le |la |les |dossier |libelle |l'|the |my |folder |label )+", "", key).strip()
    key = re.sub(r" (folder|label)$", "", key).strip()
    for words, folder in SYSTEM_FOLDERS:
        if key in words:
            return folder
    for label in labels:
        if normalize(label) == key:
            return label_folder(label)
    close = [label for label in labels if key in normalize(label)]
    return label_folder(close[0]) if len(close) == 1 else None


def label_folder(label: str) -> Folder:
    return Folder(
        f"libellé « {label} »", "label/" + quote_plus(label), "label:" + _label_word(label), (f'"{label}"',)
    )


def _label_word(label: str) -> str:
    """How a search names a label: lower case, spaces and slashes as dashes (« Mes factures »
    → « mes-factures »)."""
    return re.sub(r"[\s/]+", "-", label.strip().lower())


def search_query(sender: str | None, subject: str | None, folder: Folder, unread_only: bool) -> str:
    parts = [folder.search] if folder.search else []
    if sender and sender.strip():
        parts.append(f"from:({sender.strip()})")
    if subject and subject.strip():
        parts.append(f"subject:({subject.strip()})")
    if unread_only:
        parts.append("is:unread")
    return " ".join(parts)


def search_fragment(query: str) -> str:
    return "search/" + quote(query, safe="")


# --- the tabs ---------------------------------------------------------------------------------


def gmail_title(title: str, account: str) -> bool:
    """A page of Gmail for this account: « Boîte de réception (2) - adresse - Gmail »."""
    return normalize(clean(title)).endswith(f" - {account.lower()} - gmail")


def window_shows(title: str, account: str) -> bool:
    """A browser window whose tab shown is Gmail's for this account: « … - adresse - Gmail —
    Mozilla Firefox », « … - Gmail - Google Chrome », « … - Gmail et 2 pages de plus - … »."""
    return f" - {account.lower()} - gmail" in normalize(clean(title))


def page_title(title: str, account: str) -> str:
    """« Boîte de réception (2) » of « Boîte de réception (2) - adresse - Gmail »."""
    cleaned = clean(title)
    end = f" - {account} - Gmail"
    return cleaned[: -len(end)] if cleaned.lower().endswith(end.lower()) else cleaned


TITLE_COUNT = re.compile(r"\((\d[\d\s.,]*)\)$")


def unread_in_title(title: str, account: str) -> int | None:
    """The inbox's unread messages, from its page's title (« Boîte de réception (2) »; no
    number: none); None for another page of Gmail."""
    page = page_title(title, account)
    if not page.startswith(INBOX.titles):
        return None
    found = TITLE_COUNT.search(page)
    return int(re.sub(r"\D", "", found.group(1))) if found else 0


def is_compose_title(title: str) -> bool:
    return normalize(clean(title)).startswith(("nouveau message", "new message", "compose mail"))


LOGIN_TITLES = (
    "connexion - comptes google",
    "sign in - google accounts",
    "comptes google",
    "google accounts",
)


@dataclass
class Place:
    """A document (a tab) of the browser, and the window holding it."""

    window: AppWindow
    document: Node  # its name and states only
    tab: Node | None  # its page tab
    behind: bool = False  # Windows: a tab behind, its page not published (``document``: the tab)

    @property
    def title(self) -> str:
        return clean(self.document.name)

    @property
    def shown(self) -> bool:
        return not self.behind and self._shown

    @property
    def _shown(self) -> bool:
        return self.document.has(SHOWING) or (self.tab is not None and self.tab.has(SELECTED))


def _browser(window: AppWindow) -> bool:
    app = normalize(window.app)
    return any(b in app for b in BROWSERS)


async def places(a11y: Accessibility) -> list[Place]:
    """Every tab of the browsers' windows."""
    found = []
    for window in await a11y.windows():
        if not _browser(window):
            continue
        documents, tabs = await a11y.documents(window.ref)
        if window.ref[0] == "hwnd":
            found += _windows_places(window, documents, tabs)
            continue
        named = {clean(t.name): t for t in tabs}
        for document in documents:
            found.append(Place(window, document, named.get(clean(document.name))))
    return found


# Chrome may add to a tab's name what its hover card says (« … - Gmail - Memory usage - 312 MB »)
TAB_TITLE = re.compile(r"^(.* - \S+@\S+ - gmail)\b.*$", re.IGNORECASE)


def _windows_places(window: AppWindow, documents: list[Node], tabs: list[Node]) -> list[Place]:
    """The page of the tab shown, then the tabs behind (no page published: their title alone)."""
    front = next((t for t in tabs if t.has(SELECTED)), None)
    found = []
    for document in documents:
        title = clean(document.name)
        own = front if front is not None and title and clean(front.name).startswith(title) else None
        found.append(Place(window, document, own))
    for tab in tabs:
        if tab is front:
            continue
        title = TAB_TITLE.sub(r"\1", clean(tab.name))
        found.append(Place(window, replace(tab, role="document web", name=title), tab, behind=True))
    return found


def login_shown(found: list[Place]) -> bool:
    return any(
        normalize(p.title).startswith(LOGIN_TITLES) or "accounts.google" in normalize(p.title) for p in found
    )


def gmail_places(found: list[Place], account: str) -> list[Place]:
    """The tabs showing Gmail's lists or conversations for ``account`` (not a message being
    written in a tab of its own), the one on screen first."""
    tabs = [
        p
        for p in found
        if gmail_title(p.title, account) and not is_compose_title(page_title(p.title, account))
    ]
    return sorted(tabs, key=lambda p: not p.shown)


def _compositor_window(place: Place) -> wayland.Window | None:
    """The compositor's window of a browser window: its title is the tab shown's."""
    try:
        windows = wayland.list_windows()
    except (wayland.WindowsUnavailable, OSError):
        return None
    if place.window.ref[0] == "hwnd":
        return next((w for w in windows if w.id == place.window.ref[1]), None)
    title = clean(place.window.title)
    same = [w for w in windows if clean(w.title) == title]
    if not same:
        same = [w for w in windows if clean(w.title).startswith(place.title)]
    return next((w for w in same if w.active), same[0] if same else None)


def _default_action(node: Node) -> int | None:
    if ACTION not in node.interfaces or not node.actions:
        return None
    folded = [normalize(a) for a in node.actions]
    for name in ("click", "press", "jump", "switch", "activate", "select", "open"):
        if name in folded:
            return folded.index(name)
    return 0


async def click(a11y: Accessibility, ref: Ref) -> bool:
    node = await a11y.element(ref)
    index = _default_action(node)
    return index is not None and await a11y.do_action(ref, index)


async def full_texts(a11y: Accessibility, node: Node) -> None:
    """Texts cut at the reading's limit read again whole (a long message)."""
    for n in walk(node):
        if TEXT in n.interfaces and len(n.text) >= 1999:
            try:
                (text,) = await a11y.call(n.ref, TEXT, "GetText", "ii", (0, -1))
                n.text = text
            except Exception:
                pass


# --- driving ----------------------------------------------------------------------------------


@dataclass
class Shown:
    place: Place
    tree: Node  # the document, read
    window: wayland.Window | None  # the compositor's window (to type in it)


class Gmail:
    """The user's Gmail in the browser, for one account."""

    def __init__(self, account: str, *, open_url: Callable[[str], None] | None = None) -> None:
        self.account = account.strip().lower()
        if open_url is None:
            from orapheo.mcp_servers._common import open_with_desktop

            open_url = open_with_desktop
        self.open_url = open_url

    def shown(self, found: list[Place]) -> list[Place]:
        """Gmail's tab on screen: the one just driven (never another tab of Gmail)."""
        return [p for p in gmail_places(found, self.account) if p.shown]

    def url(self, fragment: str = "inbox", base: str | None = None) -> str:
        return (base or GMAIL.format(account=self.account)) + "#" + fragment

    # -- finding and reading ------------------------------------------------------------------

    async def place(self, a11y: Accessibility) -> Place | None:
        found = await places(a11y)
        tabs = gmail_places(found, self.account)
        if not tabs and login_shown(found):
            raise ToolError(LOGIN)
        return tabs[0] if tabs else None

    async def read(self, a11y: Accessibility, place: Place) -> Node:
        """Its page (of a tab behind on Windows: nothing but the tab)."""
        return common(await a11y.tree(place.document.ref))

    async def wait(
        self,
        a11y: Accessibility,
        accept: Callable[[Place, Node], bool],
        *,
        among: Callable[[list[Place]], list[Place]] | None = None,
        wait_s: float = LOAD_WAIT_S,
        what: str = "la page de Gmail",
    ) -> tuple[Place, Node]:
        """The first tab ``accept`` takes once loaded (not busy, the same twice)."""
        among = among or (lambda found: gmail_places(found, self.account))
        deadline = time.monotonic() + wait_s
        previous = None
        while True:
            found = await places(a11y)
            for place in among(found):
                if place.behind:
                    continue
                tree = await self.read(a11y, place)
                if tree.has(BUSY) or not accept(place, tree):
                    continue
                key = (place.title, sum(1 for _ in walk(tree)))
                if key == previous:
                    return place, tree
                previous = key
                break
            else:
                previous = None
                if login_shown(found):
                    raise ToolError(LOGIN)
            if time.monotonic() >= deadline:
                raise ToolError(f"{what} ne s'est pas affichée à temps (navigateur lent, ou Gmail ailleurs)")
            await asyncio.sleep(POLL_S)

    async def bring(self, a11y: Accessibility, place: Place) -> Place:
        """A tab behind on Windows shown in its window (its page is published then)."""
        if not place.behind:
            return place
        tab = place.tab
        if tab is None or not await click(a11y, tab.ref):
            raise ToolError("l'onglet de Gmail ne s'affiche pas")

        def same(found: list[Place]) -> list[Place]:
            return [p for p in found if p.tab is not None and p.tab.ref == tab.ref]

        place, _tree = await self.wait(a11y, lambda p, t: True, among=same, what="l'onglet de Gmail")
        return place

    async def opened(self, a11y: Accessibility, fragment: str = "inbox", *, touch: bool = True) -> Place:
        """The Gmail tab, opened when there is none; without ``touch``, one behind stays there."""
        place = await self.place(a11y)
        if place is not None:
            return await self.bring(a11y, place) if touch else place
        self.open_url(self.url(fragment))
        place, _tree = await self.wait(a11y, lambda p, t: unread_count(t) is not None, what="Gmail")
        return place

    # -- going to a page of Gmail ---------------------------------------------------------------

    async def show(
        self, a11y: Accessibility, fragment: str, accept: Callable[[Place, Node], bool], what: str
    ) -> Shown:
        """The Gmail tab brought to the front and taken to ``#fragment``; its page once loaded."""
        place = await self.place(a11y)
        if place is None:
            self.open_url(self.url(fragment))
            place, tree = await self.wait(a11y, accept, what=what)
            return Shown(place, tree, _compositor_window(place))
        place = await self.bring(a11y, place)
        if not place.shown and place.tab is not None:
            if not await click(a11y, place.tab.ref):
                raise ToolError("l'onglet de Gmail ne s'affiche pas")
            await asyncio.sleep(0.3)
        window = await self._front(place)
        base = await self.base(a11y, place)
        if not await asyncio.to_thread(_type_address, window, self.url(fragment, base)):
            raise ToolError(
                "adresse non tapée dans l'onglet de Gmail (la fenêtre n'est pas passée au premier plan)"
            )
        place, tree = await self.wait(a11y, accept, what=what)
        return Shown(place, tree, window)

    async def _front(self, place: Place) -> wayland.Window:
        """The browser window in front, showing Gmail's tab: the keys go to it."""
        deadline = time.monotonic() + 2.0
        window = None
        while time.monotonic() < deadline:
            window = await asyncio.to_thread(_compositor_window, place)
            if window is not None and not window.active:
                with contextlib.suppress(wayland.WindowsUnavailable, OSError):  # tried again
                    await asyncio.to_thread(wayland.activate, window.id)
            elif window is not None and window_shows(window.title, self.account):
                return window
            await asyncio.sleep(0.15)
        raise ToolError("le navigateur ne passe pas au premier plan sur l'onglet de Gmail")

    async def base(self, a11y: Accessibility, place: Place | None = None) -> str:
        """Gmail's address for this account as the browser has it (``…/mail/u/1/``), read in its
        tab (opened when there is none): Google Contacts only knows the account by its number."""
        place = await self.bring(a11y, place) if place else await self.opened(a11y)
        found = GMAIL_AT.match(await a11y.document_url(place.document.ref))
        return found.group(0) if found else GMAIL.format(account=self.account)


def _type_address(window: wayland.Window, url: str) -> bool:
    """``url`` typed in the address bar of the window in front (as web.navigate)."""
    if not keyboard.available():
        return False
    try:
        front = wayland.front_window()
        if front is None or front.id != window.id:
            return False
        keyboard.press("ctrl+l")
        time.sleep(0.2)
        keyboard.press("BackSpace")
        keyboard.press("BackSpace")
        keyboard.type_text(url)
        time.sleep(0.1)
        keyboard.press("Delete")
        keyboard.press("Return")
    except (wayland.WindowsUnavailable, RuntimeError, OSError, ValueError):
        return False
    return True


def press_in(window: wayland.Window | None, keys: str) -> None:
    """Keys sent only if ``window`` is in front."""
    front = wayland.front_window()
    if window is None or front is None or front.id != window.id:
        raise ToolError("la fenêtre de Gmail n'est plus au premier plan : rien n'a été tapé")
    keyboard.press(keys)


# --- what the mail tools do -------------------------------------------------------------------


SEARCH_TITLES = ("Résultats de recherche", "Search results")
SEARCH_FIELDS = ("Rechercher dans les messages", "Search mail", "Search in mail")


def _accept_list(folder: Folder | None, query: str | None) -> Callable[[Place, Node], bool]:
    """The page of a folder or a search, loaded: its lines, or the words « aucune conversation »."""

    def accept(place: Place, tree: Node) -> bool:
        title = place.title
        if query is not None:
            if not title.startswith(SEARCH_TITLES):
                return False
            field_ = next((n for n in walk(tree) if n.role == "entry" and _name(n) in SEARCH_FIELDS), None)
            if field_ is None or " ".join(field_.text.split()) != " ".join(query.split()):
                return False
        elif folder is not None and not title.startswith(folder.titles):
            return False
        return bool(rows(tree)) or is_empty_list(tree)

    return accept


async def list_rows(gmail: Gmail, folder: str | None, unread_only: bool) -> tuple[Folder, list[Row], Node]:
    """The conversations of a folder, shown in Gmail's tab."""
    async with Accessibility() as a11y:
        labels = folder_labels(await gmail.read(a11y, await gmail.opened(a11y)))
        chosen = find_folder(folder, labels)
        if chosen is None:
            raise ToolError(f"aucun dossier « {folder} » dans Gmail. Libellés : {', '.join(labels)}")
        if unread_only:
            query = f"{chosen.search} is:unread".strip()
            shown = await gmail.show(
                a11y, search_fragment(query), _accept_list(None, query), "la liste de Gmail"
            )
        else:
            shown = await gmail.show(
                a11y, chosen.fragment, _accept_list(chosen, None), f"le dossier {chosen.label}"
            )
        return chosen, rows(shown.tree), shown.tree


async def signed_in(account: str) -> str:
    """For the settings' « Vérifier »: the account's name as Gmail shows it ("" when not read),
    its tab opened when there is none. ToolError when the browser is not signed in to it (LOGIN),
    or Gmail shows another account."""
    gmail = Gmail(account)
    async with Accessibility() as a11y:
        place = await gmail.opened(a11y)
        identity = own_identity(await gmail.read(a11y, place))
    if identity is None:
        return ""
    name, address = identity
    if address != gmail.account:
        raise ToolError(f"Gmail montre un autre compte : {address}")
    return name


async def watch_rows(gmail: Gmail) -> tuple[int | None, list[Row] | None, Node]:
    """For a watch: what Gmail's tab says without touching it (the tab opened when there is
    none): the unread count, and the inbox's lines when it shows the inbox (a tab of Gmail
    showing the inbox preferred, when there are several). Behind another tab on Windows: the
    unread count of its title only."""
    async with Accessibility() as a11y:
        place = await gmail.opened(a11y, touch=False)
        tabs = gmail_places(await places(a11y), gmail.account)
        place = next((p for p in tabs if p.title.startswith(INBOX.titles)), place)
        if place.behind:
            return unread_in_title(place.title, gmail.account), None, place.document
        tree = await gmail.read(a11y, place)
        listed = rows(tree) if place.title.startswith(INBOX.titles) else None
        return unread_count(tree), listed, tree


async def open_conversation(
    gmail: Gmail, sender: str | None, subject: str | None, folder: str | None, unread_only: bool, rank: int
) -> tuple[Row, Shown]:
    """The conversation meant, found with Gmail's search and opened in its tab."""
    async with Accessibility() as a11y:
        labels = folder_labels(await gmail.read(a11y, await gmail.opened(a11y)))
        chosen = find_folder(folder, labels)
        if chosen is None:
            raise ToolError(f"aucun dossier « {folder} » dans Gmail. Libellés : {', '.join(labels)}")
        query = search_query(sender, subject, chosen, unread_only)
        shown = await gmail.show(
            a11y, search_fragment(query), _accept_list(None, query), "la recherche de Gmail"
        )
        found = rows(shown.tree)
        if len(found) < rank:
            asked = " ".join(
                part
                for part in (
                    f"de « {sender} »" if sender else "",
                    f"dont l'objet contient « {subject} »" if subject else "",
                    "non lu" if unread_only else "",
                )
                if part
            )
            raise ToolError(
                f"aucun message {asked or 'reçu'} ({chosen.label}){' à ce rang' if found else ''} "
                "(recherche Gmail : " + query + ")"
            )
        row = found[rank - 1]
        before = shown.place.title
        if row.link is None or not await click(a11y, row.link):
            raise ToolError("la conversation ne s'ouvre pas (lien de Gmail sans action)")

        def opened(place: Place, tree: Node) -> bool:
            return place.title != before and bool(messages(tree))

        place, tree = await gmail.wait(a11y, opened, among=gmail.shown, what="la conversation")
        await full_texts(a11y, tree)
        return row, Shown(place, tree, shown.window)


# -- attachments ------------------------------------------------------------------------------

DOWNLOAD = re.compile(r"(?:t[ée]l[ée]charger la pi[èe]ce jointe|download attachment) (.+)", re.IGNORECASE)


def attachment_buttons(tree: Node) -> dict[str, Node]:
    """The conversation's « Télécharger la pièce jointe <name> » (« Download attachment
    <name> ») buttons by file name (the latest message's, when a file comes again)."""
    found: dict[str, Node] = {}
    for node in walk(tree):
        if node.role == "button" and (named := DOWNLOAD.fullmatch(_name(node).strip())):
            found[named.group(1).strip()] = node
    return found


EXPAND_ALL = ("tout developper", "expand all")


def _expand_button(tree: Node) -> Node | None:
    return next((n for n in walk(tree) if n.role == "button" and normalize(_name(n)) in EXPAND_ALL), None)


async def expand_all(gmail: Gmail, shown: Shown) -> Shown:
    """The conversation with its earlier messages unfolded (Gmail folds them, their attachments
    with them) when none of its « Télécharger » buttons shows: « Tout développer »."""
    button = None if attachment_buttons(shown.tree) else _expand_button(shown.tree)
    if button is None:
        return shown
    async with Accessibility() as a11y:
        if not await click(a11y, button.ref):
            return shown
        try:
            place, tree = await gmail.wait(
                a11y,
                lambda p, t: bool(attachment_buttons(t)) or _expand_button(t) is None,
                among=gmail.shown,
                wait_s=10,
                what="la conversation développée",
            )
        except ToolError:
            return shown
        await full_texts(a11y, tree)
        return Shown(place, tree, shown.window)


SAVE_TITLES = ("enregistrer sous", "confirmer l'enregistrement", "save as", "confirm save as")


def _save_dialog(window: wayland.Window | None) -> bool:
    """The desktop's window choosing where to save (COSMIC's, GNOME's portal…; Windows': the
    browser's own, known by its title, as its question « Confirmer l'enregistrement »)."""
    app = (window.app_id if window else "").lower()
    if sys.platform == "win32":
        title = normalize(clean(window.title)) if window else ""
        return any(b in app for b in BROWSERS) and title.startswith(SAVE_TITLES)
    return "filesdialog" in app or "portal" in app or "filechooser" in app


def _download_name(name: str) -> re.Pattern[str]:
    """The file as the browser names it: « x.odt », or « x(1).odt » when taken."""
    path = Path(name)
    return re.compile(re.escape(path.stem) + r" ?(\(\d+\))?" + re.escape(path.suffix), re.IGNORECASE)


def downloaded(folders: list[Path], name: str, since: float, depth: int = 0) -> Path | None:
    """The file ``name`` the browser has finished writing (no « .part » beside) since ``since``,
    in ``folders`` (and their subfolders down to ``depth``, hidden ones aside)."""
    pattern = _download_name(name)
    for folder in folders:
        for root, dirs, files in os.walk(folder):
            level = len(Path(root).relative_to(folder).parts)
            dirs[:] = [] if level >= depth else [d for d in dirs if not is_hidden(Path(root, d))]
            for file in files:
                if not pattern.fullmatch(file) or {file + ".part", file + ".crdownload"} & set(files):
                    continue
                path = Path(root, file)
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if stat.st_size > 0 and max(stat.st_mtime, stat.st_ctime) >= since - 1:
                    return path
    return None


async def download(button: Node, name: str, folders: list[Path], wider: list[Path]) -> Path:
    """Click the attachment's « Télécharger » and wait for its file: in ``folders`` (where the
    browser saves), else in ``wider`` (where its window choosing the place may have been). That
    window, when the browser opens one, is accepted with Entrée, the file renamed there first
    when its name is taken in the first of ``folders`` (« x (2).odt »); never to replace a file:
    a second question (« Remplacer ? ») is cancelled."""
    taken = next((folder for folder in folders[:1] if (folder / name).exists()), None)
    look_for = name
    async with Accessibility() as a11y:
        since = time.time()
        if not await click(a11y, button.ref):
            raise ToolError(f"le bouton « Télécharger » de « {name} » ne répond pas")
        accepted = 0.0  # when Entrée was pressed in that window
        deadline = time.monotonic() + DOWNLOAD_WAIT_S
        last_wide = 0.0
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            front = await asyncio.to_thread(wayland.front_window)
            if _save_dialog(front):
                if not accepted:
                    await asyncio.sleep(0.5)  # its name field filled
                    if taken is not None:
                        look_for = free_name(taken, Path(name).stem, Path(name).suffix).name
                        await asyncio.to_thread(_name_in, front, look_for)
                    await asyncio.to_thread(press_in, front, "Return")
                    accepted = time.monotonic()
                elif time.monotonic() - accepted > 2.0:
                    # still there: it asks something (« Remplacer ? »): never replace
                    await asyncio.to_thread(press_in, front, "Escape")
                    await asyncio.sleep(0.5)
                    front = await asyncio.to_thread(wayland.front_window)
                    if _save_dialog(front):
                        await asyncio.to_thread(press_in, front, "Escape")
                    raise ToolError(
                        f"« {name} » non enregistré : la fenêtre d'enregistrement du navigateur posait "
                        "une question (un fichier du même nom ?), annulée : rien n'a été remplacé"
                    )
                continue
            if found := await asyncio.to_thread(downloaded, folders, look_for, since):
                return found
            if time.monotonic() - last_wide > 3.0:
                last_wide = time.monotonic()
                if found := await asyncio.to_thread(downloaded, wider, look_for, since, 3):
                    return found
        raise ToolError(
            f"« {name} » : téléchargement non terminé à temps (voir les téléchargements du navigateur)"
        )


def _name_in(window: wayland.Window, name: str) -> None:
    """The name field of the window choosing where to save (focused as it opens) given ``name``."""
    press_in(window, "ctrl+a")
    time.sleep(0.1)
    press_in(window, "BackSpace")
    keyboard.type_text(name)
    time.sleep(0.2)


UNREAD_BUTTON = ("marquer comme non lu", "mark as unread")


async def keep_unread(gmail: Gmail, shown: Shown) -> bool:
    """The conversation just read marked unread again (Gmail marks it read when it opens; the
    mail on the computer is left as it was, as with Thunderbird): its « Marquer comme non lu »
    button, after which Gmail goes back to the list."""
    async with Accessibility() as a11y:
        button = next(
            (
                n
                for n in walk(shown.tree)
                if n.role == "button" and normalize(_name(n)).startswith(UNREAD_BUTTON)
            ),
            None,
        )
        if button is None or not await click(a11y, button.ref):
            return False
        try:
            await gmail.wait(
                a11y, lambda p, t: not messages(t), among=gmail.shown, wait_s=10, what="la liste de Gmail"
            )
        except ToolError:
            return False
        return True


async def back_home(gmail: Gmail) -> None:
    """Gmail's tab taken back to the inbox once the assistant is done with it: a scheduled
    check, which never touches the screen, then reads its lines. Only while the browser is still
    in front on that tab (the user may have gone elsewhere); never with an answer being written.
    Never an error: what was asked is done already."""
    try:
        await _back_home(gmail)
    except Exception:
        log.debug("Gmail's tab not taken back to the inbox", exc_info=True)


async def _back_home(gmail: Gmail) -> None:
    async with Accessibility() as a11y:
        place = next(iter(gmail.shown(await places(a11y))), None)
        if place is None or place.title.startswith(INBOX.titles):
            return
        window = await asyncio.to_thread(_compositor_window, place)
        if window is None or not window.active or composes(await gmail.read(a11y, place)):
            return
        base = await gmail.base(a11y, place)
        if not await asyncio.to_thread(_type_address, window, gmail.url(INBOX.fragment, base)):
            return
        with contextlib.suppress(ToolError):
            await gmail.wait(
                a11y, _accept_list(INBOX, None), among=gmail.shown, wait_s=10, what="la boîte de réception"
            )


async def reply(gmail: Gmail, shown: Shown, everyone: bool) -> str:
    """Click « Répondre » (or « Répondre à tous ») in the conversation shown: its field opens."""
    async with Accessibility() as a11y:
        button = reply_button(shown.tree, everyone)
        if button is None:
            raise ToolError(
                "pas de bouton « Répondre à tous » (un seul correspondant) : répondre simplement"
                if everyone
                else "pas de bouton « Répondre » dans la conversation"
            )
        before = len(composes(shown.tree))
        if not await click(a11y, button.ref):
            raise ToolError("le bouton « Répondre » ne réagit pas")

        def answering(place: Place, tree: Node) -> bool:
            return place.title == shown.place.title and len(composes(tree)) > before

        _place, tree = await gmail.wait(a11y, answering, among=gmail.shown, what="la réponse")
        compose = composes(tree)[-1]
        field_ = body_field(compose)
        if field_ is not None and not field_.has(FOCUSED):
            await a11y.grab_focus(field_.ref)
        return compose.name


async def find_contacts_page(gmail: Gmail, name: str) -> list[Contact]:
    """Google Contacts' search for ``name``, in a tab of its own, closed afterwards."""
    async with Accessibility() as a11y:
        number = GMAIL_AT.match(await gmail.base(a11y))
        if number is None:
            raise ToolError("numéro du compte Google introuvable dans l'onglet de Gmail")
        before = {p.document.ref for p in await places(a11y)}
        gmail.open_url(CONTACTS.format(number=number.group(1), query=quote(name.strip(), safe="")))

        def results(found: list[Place]) -> list[Place]:
            return [p for p in found if p.document.ref not in before]

        def loaded(place: Place, tree: Node) -> bool:
            if own_identity(tree) is None:
                return False
            listed = any(n.role == "heading" and _name(n) == "Contacts" for n in walk(tree))
            return listed or has_text(tree, "aucun resultat", "aucun contact", "no results", "no contacts")

        place, tree = await gmail.wait(a11y, loaded, among=results, what="la recherche dans Google Contacts")
        identity = own_identity(tree)
        if identity is not None and identity[1] != gmail.account:
            await _close_tab(a11y, place)
            raise ToolError(f"Google Contacts s'est ouvert sur un autre compte ({identity[1]})")
        found = contacts(tree)
        await _close_tab(a11y, place)
        return found


async def _close_tab(a11y: Accessibility, place: Place) -> None:
    """The tab closed by its own button (« Fermer l'onglet », « Close tab »)."""
    if place.tab is None:
        return
    try:
        tab = common(await a11y.tree(place.tab.ref, max_nodes=20))
    except Exception:
        return
    button = next(
        (n for n in walk(tab) if n.role == "button" and normalize(_name(n)).startswith(("fermer", "close"))),
        None,
    )
    if button is not None:
        await click(a11y, button.ref)


@dataclass
class Draft:
    place: Place
    tree: Node
    window: wayland.Window | None


def compose_url(base: str, to: list[str], cc: list[str], subject: str, body: str) -> str:
    query = [("view", "cm"), ("fs", "1")]
    query += [("to", ",".join(to))] if to else []
    query += [("cc", ",".join(cc))] if cc else []
    query += [("su", subject)] if subject else []
    query += [("body", body)] if body else []
    joined = "&".join(f"{k}={quote(v, safe='@,' if k in ('to', 'cc') else '')}" for k, v in query)
    return base + ("&" if "?" in base else "?") + joined


async def new_message(
    gmail: Gmail, to: list[str], cc: list[str], subject: str, body: str, files: list[Path]
) -> Draft:
    """A new message, filled, in a tab of its own (not sent)."""
    async with Accessibility() as a11y:
        base = await gmail.base(a11y)
        before = {p.document.ref for p in await places(a11y)}
        gmail.open_url(compose_url(base, to, cc, subject, body))

        def mine(found: list[Place]) -> list[Place]:
            return [
                p
                for p in found
                if p.document.ref not in before
                and gmail_title(p.title, gmail.account)
                and is_compose_title(page_title(p.title, gmail.account))
            ]

        def ready(place: Place, tree: Node) -> bool:
            compose = composes(tree)
            return bool(compose) and not has_text(tree, "chargement en cours", "loading")

        place, tree = await gmail.wait(a11y, ready, among=mine, what="le nouveau message")
        window = _compositor_window(place)
        if files:
            tree = await attach(gmail, a11y, place, tree, window, files)
        return Draft(place, tree, window)


async def attach(
    gmail: Gmail,
    a11y: Accessibility,
    place: Place,
    tree: Node,
    window: wayland.Window | None,
    files: list[Path],
) -> Node:
    """Paste the files in the message's text (the clipboard given back afterwards)."""
    compose = composes(tree)
    field_ = body_field(compose[-1]) if compose else None
    if field_ is None or window is None:
        raise ToolError("champ du texte du message introuvable : pièces jointes non ajoutées")
    try:
        saved = await asyncio.to_thread(clipboard.read)
    except clipboard.ClipboardUnavailable as exc:
        raise ToolError(f"presse-papiers indisponible : pièces jointes non ajoutées ({exc})") from exc
    try:
        await asyncio.to_thread(clipboard.copy_files, files)
        await a11y.grab_focus(field_.ref)
        await asyncio.sleep(0.2)
        await asyncio.to_thread(press_in, window, "ctrl+End")
        await asyncio.to_thread(press_in, window, "ctrl+v")
        await asyncio.sleep(0.5)
    finally:
        await asyncio.to_thread(clipboard.restore, saved)

    def attached(p: Place, t: Node) -> bool:
        if p.document.ref != place.document.ref:
            return False
        added = " ".join(_name(n) + " " + _text(n) for n in walk(t))
        return all(f.name in added for f in files) and not has_text(t, "importation en cours", "uploading")

    _place, tree = await gmail.wait(
        a11y, attached, among=lambda found: [p for p in found if p.document.ref == place.document.ref],
        wait_s=ATTACH_WAIT_S, what="l'ajout des pièces jointes",
    )  # fmt: skip
    return tree


async def send(gmail: Gmail, place: Place, compose_name: str | None) -> str:
    """Send the message being written in this tab (Ctrl+Entrée in its text): '' once Gmail says
    « Message envoyé » (or closes the message's tab), else what it says."""
    async with Accessibility() as a11y:
        tree = await gmail.read(a11y, place)
        found = composes(tree)
        if compose_name:
            found = [c for c in found if c.name == compose_name] or found
        if not found:
            raise ToolError("aucun message en cours de rédaction dans cet onglet de Gmail")
        field_ = body_field(found[-1])
        if not place.shown and place.tab is not None:
            await click(a11y, place.tab.ref)
            await asyncio.sleep(0.3)
        window = await gmail._front(place)
        if field_ is not None:
            await a11y.grab_focus(field_.ref)
            await asyncio.sleep(0.2)
        before = await gmail.read(a11y, place)
        sent_before, alerts_before = _sent_marks(before), set(_alerts(before))
        await asyncio.to_thread(press_in, window, "ctrl+Return")
        deadline = time.monotonic() + SEND_WAIT_S
        while time.monotonic() < deadline:
            await asyncio.sleep(0.4)
            now = [p for p in await places(a11y) if _same(p, place)]
            if not now:
                return ""  # the message's own tab, closed by Gmail once sent
            if now[0].behind:
                continue  # another tab shown meanwhile: nothing known of this one
            after = await gmail.read(a11y, now[0])
            if _sent_marks(after) > sent_before:
                return ""
            alert = next((a for a in _alerts(after) if a not in alerts_before), None)
            if alert is not None and not has_text(after, "envoi en cours", "sending"):
                return f"Gmail répond : « {alert} » (message non envoyé)"
        return "Gmail n'a pas confirmé l'envoi à temps : vérifier le message (read_window)"


def _same(found: Place, place: Place) -> bool:
    """The tab of ``place``, still there (behind another one on Windows: known by its tab)."""
    if found.document.ref == place.document.ref:
        return True
    return found.behind and found.tab is not None and place.tab is not None and found.tab.ref == place.tab.ref


def _sent_marks(tree: Node) -> int:
    """Gmail's « Message envoyé » (« Message sent ») notices on the page (an earlier one may still
    be shown)."""
    return sum(
        1
        for n in walk(tree)
        if n.role in ("section", "static")
        and normalize(_text(n) or _name(n)).rstrip(".") in ("message envoye", "message sent")
    )


# (« Envoi… Annuler », « Sending… Undo »: not an answer)
SENDING = re.compile(r"annuler|envoi\s*(…|\.\.\.|en cours)|undo|sending")


def _alerts(tree: Node) -> list[str]:
    """What Gmail's alerts and dialogs say (its « Annuler » after sending aside)."""
    said = []
    for node in walk(tree):
        if node.role in ("alert", "dialog"):
            text = clean(" ".join(leaf_texts(node)) or _name(node))
            if text and not SENDING.match(normalize(text)):
                said.append(text)
    return said


async def drafts(gmail: Gmail) -> list[tuple[Place, Compose]]:
    """The messages being written, in every tab of Gmail (new ones in their tab, answers)."""
    async with Accessibility() as a11y:
        found = []
        tabs = [p for p in await places(a11y) if gmail_title(p.title, gmail.account)]
        for place in tabs:
            if not place.behind:
                found += [(place, c) for c in composes(await gmail.read(a11y, place))]
        if found:
            return found
        for place in tabs:  # Windows: a new message in a tab behind, shown to be read
            if place.behind and is_compose_title(page_title(place.title, gmail.account)):
                place = await gmail.bring(a11y, place)
                found += [(place, c) for c in composes(await gmail.read(a11y, place))]
        return found
