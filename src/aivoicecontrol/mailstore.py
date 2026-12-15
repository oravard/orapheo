"""The user's mail as Thunderbird keeps it on this computer: no server, no password.

Each folder has an index (``<folder>.msf``, Mork format: see mork.py) holding every message's
sender, subject, date and flags, kept up to date by Thunderbird while it runs, also for the
messages it did not download. Folders live in ``ImapMail/<server>/`` (IMAP accounts) and
``Mail/<account>/`` (local folders, POP), subfolders in ``<folder>.sbd/``.

When Thunderbird is closed, the indexes stay as it left them: that is said with the list.

A message's text comes from the folder's local copy (« Berkeley » mailbox ``<folder>`` next to
the index, or a « maildir » folder): the index gives where it starts (``storeToken``) and its
size (``offlineMsgSize``); its Message-ID is checked, the index may be behind.
"""

from __future__ import annotations

import contextlib
import email
import email.header
import email.message
import email.parser
import email.policy
import email.utils
import html
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

from aivoicecontrol.mork import Mork, MorkError
from aivoicecontrol.userdirs import normalize

log = logging.getLogger(__name__)

MSGS_TABLE = "ns:msg:db:table:kind:msgs"
READ, EXPUNGED, HAS_RE, OFFLINE = 0x1, 0x8, 0x10, 0x80  # nsMsgMessageFlags
ATTACHMENT = 0x10000000
MAX_MESSAGE_BYTES = 30_000_000  # a larger one (big attachments) is not read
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
    address: str = ""  # the sender's address
    message_id: str = ""  # without < >
    folder: Folder | None = field(default=None, compare=False)
    token: str = ""  # where the local copy is: offset in the mailbox, or file name (maildir)
    size: int = 0  # bytes of the local copy; 0: not on this computer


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
        try:
            size = int(row.get("offlineMsgSize") or "0", 16) if flags & OFFLINE else 0
        except ValueError:
            size = 0
        messages.append(
            Message(
                datetime.fromtimestamp(stamp),
                name or address,
                subject,
                not flags & READ,
                address=address.lower(),
                message_id=row.get("message-id", "").strip().strip("<>"),
                folder=folder,
                token=row.get("storeToken") or row.get("msgOffset", ""),
                size=size,
            )
        )
    messages.sort(key=lambda m: m.date, reverse=True)
    return messages


class NotStored(Exception):
    """The message's text is not on this computer (or the index is behind)."""


def message_source(message: Message) -> bytes:
    """The message as received (headers and body), from the folder's local copy. Raises
    NotStored / OSError.

    A message just arrived is often already written at the end of the mailbox while the index
    does not tell yet (Thunderbird writes it later: seen 3 min after): then it is looked for
    there by its Message-ID."""
    if message.folder is None:
        raise NotStored("message non téléchargé sur cet ordinateur")
    if message.size > MAX_MESSAGE_BYTES:
        raise NotStored(f"message trop gros ({message.size // 1_000_000} Mo)")
    store = message.folder.index.with_suffix("")
    if not message.size or not message.token:
        data = _recent_copy(store, message.message_id)
    elif store.is_dir():  # maildir: one file per message
        path = store / "cur" / message.token
        if not path.is_file():
            raise NotStored("copie locale introuvable")
        data = path.read_bytes()[: message.size + 1024]
    else:
        try:
            offset = int(message.token)
        except ValueError as exc:
            raise NotStored("position du message inconnue") from exc
        with open(store, "rb") as fh:
            fh.seek(offset)
            data = fh.read(message.size)
    if data.startswith(b"From "):  # the mailbox's separator line
        data = data.split(b"\n", 1)[1] if b"\n" in data else b""
    if message.message_id and _message_id(data) != message.message_id:
        raise NotStored("copie locale pas encore à jour")
    return data


RECENT_BYTES = 64_000_000  # end of a mailbox searched for a message the index does not place yet
RECENT_FILES = 200  # newest files of a maildir folder searched so
SEPARATOR = b"\nFrom - "  # Thunderbird's line between two messages of a mailbox


def _message_id(data: bytes) -> str:
    headers = email.parser.BytesHeaderParser().parsebytes(data[:65536])
    return (headers.get("Message-ID") or "").strip().strip("<>")


def _recent_copy(store: Path, message_id: str) -> bytes:
    """A message the index does not place yet, by its Message-ID header, at the end of the
    mailbox (or among the newest files of a maildir). Raises NotStored."""
    if not message_id:
        raise NotStored("message non téléchargé sur cet ordinateur")
    header = re.compile(rb"(?im)^message-id:[ \t]*<" + re.escape(message_id.encode()) + rb">")
    if store.is_dir():
        files = sorted((store / "cur").glob("*"), key=lambda f: f.stat().st_mtime, reverse=True)
        for path in files[:RECENT_FILES]:
            data = path.read_bytes()[:MAX_MESSAGE_BYTES]
            if header.search(data[:65536]) and _message_id(data) == message_id:
                return data
        raise NotStored("message non téléchargé sur cet ordinateur")
    try:
        size = store.stat().st_size
        with open(store, "rb") as fh:
            start = max(0, size - RECENT_BYTES)
            fh.seek(start)
            tail = fh.read()
    except FileNotFoundError as exc:
        raise NotStored("message non téléchargé sur cet ordinateur") from exc
    for found in reversed(list(header.finditer(tail))):  # the last copy (also: not a quoted one)
        begin = tail.rfind(SEPARATOR, 0, found.start())
        if begin < 0 and start > 0:
            continue  # its beginning is before the part read
        begin = begin + 1 if begin >= 0 else 0
        end = tail.find(SEPARATOR, found.end())
        data = tail[begin : end + 1 if end >= 0 else len(tail)]
        if data.startswith(b"From "):
            data = data.split(b"\n", 1)[1] if b"\n" in data else b""
        if _message_id(data) == message_id:  # its own header, not another message's
            return data
    raise NotStored("message non téléchargé sur cet ordinateur")


@dataclass(frozen=True)
class Person:
    name: str
    address: str


@dataclass(frozen=True)
class MessageText:
    sender: Person
    to: list[Person]
    cc: list[Person]
    subject: str
    date: datetime | None
    text: str  # the body as plain text
    attachments: list[str]  # file names


def _people(value: str | None) -> list[Person]:
    return [Person(n.strip(), a.strip().lower()) for n, a in email.utils.getaddresses([value or ""]) if a]


def parse_message(data: bytes) -> MessageText:
    """A message's sender, recipients, subject, text (the plain part, else the HTML one turned
    into text) and attachment names."""
    msg = email.message_from_bytes(data, policy=email.policy.default)

    def header(name: str) -> str:
        try:
            return str(msg.get(name) or "")
        except (ValueError, LookupError, UnicodeError, IndexError):
            return _text(str(msg.get_all(name, [""])[0]))

    try:
        date = email.utils.parsedate_to_datetime(header("Date")).astimezone().replace(tzinfo=None)
    except (TypeError, ValueError, IndexError):
        date = None
    senders = _people(header("From"))
    bodies = [msg.get_body(preferencelist=(kind,)) for kind in ("plain", "html")]
    text = ""
    for body in bodies:  # the plain part, unless it is (nearly) empty: some mailers leave it so
        if body is not None and len("".join(text.split())) < 20:
            text = tidy_text(_content(body)) or text
    attachments = []
    for part in msg.iter_attachments() if msg.is_multipart() else []:
        name = part.get_filename()
        if name and part not in bodies:
            attachments.append(name)
    return MessageText(
        sender=senders[0] if senders else Person("", ""),
        to=_people(header("To")),
        cc=_people(header("Cc")),
        subject=header("Subject").strip(),
        date=date,
        text=text,
        attachments=attachments,
    )


def attachment_files(data: bytes) -> list[tuple[str, bytes]]:
    """A message's attachments: (file name, content), in order."""
    msg = email.message_from_bytes(data, policy=email.policy.default)
    if not msg.is_multipart():
        return []
    bodies = [msg.get_body(preferencelist=(kind,)) for kind in ("plain", "html")]
    found = []
    for part in msg.iter_attachments():
        name = part.get_filename()
        if not name or part in bodies:
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            found.append((name, payload))
    return found


def _content(part: email.message.EmailMessage) -> str:
    try:
        content = part.get_content()
    except (LookupError, UnicodeError, ValueError):
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
    if not isinstance(content, str):
        return ""
    if part.get_content_type() == "text/html":
        return html_text(content)
    if str(part.get_param("format") or "").lower() == "flowed":
        return unflowed(content, str(part.get_param("delsp") or "").lower() == "yes")
    return content


def unflowed(text: str, delsp: bool = False) -> str:
    """« format=flowed » text (RFC 3676, Thunderbird's): a line ending with a space goes on with
    the next one; the signature line « -- » stays."""
    out: list[str] = []
    joining = False
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith(" "):  # space-stuffed
            line = line[1:]
        if joining and out:
            out[-1] += line
        else:
            out.append(line)
        joining = line.endswith(" ") and line != "-- "
        if joining and delsp:
            out[-1] = out[-1][:-1]
    return "\n".join(out)


def tidy_text(text: str) -> str:
    """Line ends, spaces at line ends and runs of blank lines tidied."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


PARAGRAPHS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote", "pre", "hr"}
LINES = {"div", "li", "tr", "section", "article", "header", "footer", "dd", "dt", "address"}
HIDDEN = {"script", "style", "head", "title", "template"}


class _HtmlText(HTMLParser):
    """HTML mail to text: a line per « div » (mailers write a line so), a blank line around
    paragraphs, lists and quotes, list items with « - », links with their address when it
    differs from their text, quoted parts with « > »."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.words: list[str] = []
        self.hidden = 0
        self.quote = 0
        self.link: str | None = None
        self.link_text: list[str] = []

    def _line(self, empty_too: bool = False) -> None:
        text = " ".join("".join(self.words).split())
        self.words = []
        if text or empty_too:
            self.lines.append("> " * self.quote + text if text else "")

    def _paragraph(self) -> None:
        self._line()
        if self.lines and self.lines[-1]:
            self.lines.append("")

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN:
            self.hidden += 1
        elif tag == "br":
            self._line(empty_too=True)
        elif tag in PARAGRAPHS:
            self._paragraph()
            self.quote += tag == "blockquote"
        elif tag in LINES:
            self._line()
            if tag == "li":
                self.words.append("- ")
        elif tag == "a":
            self.link = dict(attrs).get("href") or None
            self.link_text = []
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt and not self.hidden:
                self.words.append(f"[{alt}]")

    def handle_endtag(self, tag):
        if tag in HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        elif tag in PARAGRAPHS:
            self._paragraph()
            if tag == "blockquote":
                self.quote = max(0, self.quote - 1)
        elif tag in LINES:
            self._line()
        elif tag == "a" and self.link is not None:
            label = " ".join("".join(self.link_text).split())
            target = self.link
            if target.startswith(("http:", "https:")) and target.rstrip("/") not in label:
                self.words.append(f" ({target})")
            self.link = None

    def handle_data(self, data):
        if self.hidden:
            return
        if self.link is not None:
            self.link_text.append(data)
        self.words.append(data)


def html_text(source: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(source)
        parser.close()
    except (AssertionError, ValueError):  # broken HTML: its text without the tags
        return tidy_text(html.unescape(re.sub(r"<[^>]+>", " ", source)))
    parser._line()
    return tidy_text("\n".join(parser.lines))


def identities(profile: Path) -> list[Person]:
    """The user's own names and addresses (Thunderbird's identities, prefs.js)."""
    try:
        prefs = (profile / "prefs.js").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    values: dict[str, dict[str, str]] = {}
    pattern = r'user_pref\("mail\.identity\.([^.]+)\.(fullName|useremail)",\s*"((?:[^"\\]|\\.)*)"\);'
    for ident, key, value in re.findall(pattern, prefs):
        values.setdefault(ident, {})[key] = re.sub(r"\\(.)", r"\1", value)
    return [
        Person(v.get("fullName", "").strip(), v.get("useremail", "").strip().lower()) for v in values.values()
    ]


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
    if os.name == "nt":
        import psutil

        return any((p.info["name"] or "").lower() == "thunderbird.exe" for p in psutil.process_iter(["name"]))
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
    "MessageText",
    "MorkError",
    "NotStored",
    "Person",
    "SentMessage",
    "find_folders",
    "folders",
    "html_text",
    "identities",
    "message_source",
    "parse_message",
    "read_messages",
    "sent_messages",
    "thunderbird_running",
    "updated_at",
]
