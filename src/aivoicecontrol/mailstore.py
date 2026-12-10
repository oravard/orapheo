"""The user's mail as Thunderbird keeps it on this computer: no server, no password.

Each folder has an index (``<folder>.msf``, Mork format: see mork.py) holding every message's
sender, subject, date and flags, kept up to date by Thunderbird while it runs, also for the
messages it did not download. Folders live in ``ImapMail/<server>/`` (IMAP accounts) and
``Mail/<account>/`` (local folders, POP), subfolders in ``<folder>.sbd/``.

When Thunderbird is closed, the indexes stay as it left them: that is said with the list.
"""

from __future__ import annotations

import contextlib
import email.header
import email.utils
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from aivoicecontrol.mork import Mork, MorkError
from aivoicecontrol.userdirs import normalize

log = logging.getLogger(__name__)

MSGS_TABLE = "ns:msg:db:table:kind:msgs"
READ, EXPUNGED, HAS_RE = 0x1, 0x8, 0x10  # nsMsgMessageFlags
ATTACHMENT = 0x10000000
SENT_WORDS = ("sent", "envoy", "gesendet", "enviad", "inviat")  # « [Gmail]/Messages envoyés », « Sent »
INBOX_WORDS = {"inbox", "boite de reception", "reception", "boite", "courrier entrant", "boite mail"}


@dataclass(frozen=True)
class Folder:
    account: str  # server or account directory name: « imap.gmail.com », « Local Folders »
    name: str  # « INBOX », « [Gmail]/Important », « appart pacé/AJP »
    index: Path

    @property
    def is_inbox(self) -> bool:
        return self.name.upper() == "INBOX"

    @property
    def label(self) -> str:
        return "boîte de réception" if self.is_inbox else self.name


@dataclass(frozen=True)
class Message:
    date: datetime
    sender: str  # the name when there is one, else the address
    subject: str
    unread: bool


def folders(profile: Path) -> list[Folder]:
    found = []
    for root in ("ImapMail", "Mail"):
        for account in sorted((profile / root).glob("*/")):
            for index in sorted(account.rglob("*.msf")):
                parts = index.relative_to(account).with_suffix("").parts
                name = "/".join(p.removesuffix(".sbd") for p in parts)
                found.append(Folder(account.name, name, index))
    return found


def find_folders(available: list[Folder], wanted: str | None) -> list[Folder]:
    """The inboxes of every account by default; else the folders matching ``wanted`` (whole
    path, or its last part, without accents or case)."""
    key = normalize(wanted or "").strip(" /")
    if not key or key in INBOX_WORDS:
        return [f for f in available if f.is_inbox]
    exact = [f for f in available if key in (normalize(f.name), normalize(f.name.rsplit("/", 1)[-1]))]
    if exact:
        return exact
    return [f for f in available if key in normalize(f.name)]


def _text(header: str) -> str:
    """A header value as written by the sender (« =?UTF-8?B?…?= ») made readable."""
    try:
        return str(email.header.make_header(email.header.decode_header(header))).strip()
    except (ValueError, LookupError, UnicodeError):
        return header.strip()


def read_messages(folder: Folder) -> list[Message]:
    """Messages of the folder, most recent first. Raises OSError / MorkError."""
    index = Mork.read(folder.index)
    messages = []
    for row in index.table_rows(MSGS_TABLE):
        try:
            flags = int(row.get("flags") or "0", 16)
            stamp = int(row.get("date") or row.get("dateReceived") or "0", 16)
        except ValueError:
            continue
        if flags & EXPUNGED or not stamp:
            continue
        name, address = email.utils.parseaddr(_text(row.get("sender", "")))
        subject = _text(row.get("subject", "")) or "(sans objet)"
        if flags & HAS_RE:  # Thunderbird keeps « Re: » apart
            subject = f"Re: {subject}"
        messages.append(Message(datetime.fromtimestamp(stamp), name or address, subject, not flags & READ))
    messages.sort(key=lambda m: m.date, reverse=True)
    return messages


@dataclass(frozen=True)
class SentMessage:
    date: datetime
    recipients: str  # as written: « Gérard <g@example.org>, … »
    subject: str
    attachment: bool


def sent_messages(profile: Path, since: datetime) -> list[SentMessage]:
    """Messages of the « sent » folders dated from ``since`` (to the minute: the Date header),
    most recent first; an index being rewritten is skipped."""
    found = []
    for folder in folders(profile):
        if not any(word in normalize(folder.name) for word in SENT_WORDS):
            continue
        try:
            rows = Mork.read(folder.index).table_rows(MSGS_TABLE)
        except (OSError, MorkError):
            continue
        for row in rows:
            try:
                stamp = int(row.get("date") or "0", 16)
                flags = int(row.get("flags") or "0", 16)
            except ValueError:
                continue
            date = datetime.fromtimestamp(stamp)
            if flags & EXPUNGED or date.timestamp() < since.timestamp() - 60:
                continue
            subject = _text(row.get("subject", ""))
            if flags & HAS_RE:
                subject = f"Re: {subject}"
            found.append(
                SentMessage(date, _text(row.get("recipients", "")), subject, bool(flags & ATTACHMENT))
            )
    found.sort(key=lambda m: m.date, reverse=True)
    return found


def thunderbird_running() -> bool:
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (proc / "comm").read_text().strip().startswith("thunderbird"):
                return True
        except OSError:
            continue
    return False


def updated_at(chosen: list[Folder]) -> datetime | None:
    stamps = []
    for folder in chosen:
        with contextlib.suppress(OSError):
            stamps.append(os.stat(folder.index).st_mtime)
    return datetime.fromtimestamp(max(stamps)) if stamps else None


__all__ = [
    "Folder",
    "Message",
    "MorkError",
    "SentMessage",
    "find_folders",
    "folders",
    "read_messages",
    "sent_messages",
    "thunderbird_running",
    "updated_at",
]
