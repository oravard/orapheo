"""Contacts of the user's address books, to address mail by name (« écris à Arthur »).

Thunderbird keeps its address books as SQLite databases in the profile (``abook*.sqlite``,
``history.sqlite`` for the collected addresses). While it runs it holds them locked, with the
latest changes in their write-ahead log: they are read from a temporary copy.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from aivoicecontrol.userdirs import normalize

THUNDERBIRD_HOMES = [
    "~/.thunderbird",
    "~/.var/app/net.thunderbird.Thunderbird/.thunderbird",
    "~/.var/app/org.mozilla.Thunderbird/.thunderbird",
    "~/snap/thunderbird/common/.thunderbird",
]
if os.name == "nt":
    THUNDERBIRD_HOMES = [os.path.join(os.environ.get("APPDATA", "~/AppData/Roaming"), "Thunderbird")]
EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


@dataclass(frozen=True)
class Contact:
    name: str
    email: str
    popularity: int = 0

    def __str__(self) -> str:
        return f"{self.name} <{self.email}>" if self.name else self.email


def thunderbird_profile(homes: list[str] | None = None) -> Path | None:
    """The default Thunderbird profile: the install's default, else the profile marked default."""
    for home in homes or THUNDERBIRD_HOMES:
        base = Path(home).expanduser()
        ini = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            ini.read(base / "profiles.ini", encoding="utf-8")
        except (configparser.Error, OSError):
            continue
        installs = {
            ini[s]["Default"] for s in ini.sections() if s.startswith("Install") and "Default" in ini[s]
        }
        profiles = [ini[s] for s in ini.sections() if s.startswith("Profile") and ini[s].get("Path")]
        profiles.sort(key=lambda p: (p["Path"] not in installs, p.get("Default") != "1"))
        for entry in profiles:
            path = Path(entry["Path"])
            if entry.get("IsRelative", "1") == "1":
                path = base / path
            if path.is_dir():
                return path
    return None


def thunderbird_contacts(profile: Path) -> list[Contact]:
    """Every contact with an address, from all the address books of the profile. One address
    can bear several names (« Gérard », a test contact, has the user's own address): each is
    kept; an entry without a name only when the address has none."""
    contacts: dict[tuple[str, str], Contact] = {}
    books = [*sorted(profile.glob("abook*.sqlite")), profile / "history.sqlite"]
    with tempfile.TemporaryDirectory(prefix="aivc-abook-") as tmp:
        for book in books:
            if not book.is_file():
                continue
            copy = Path(tmp) / book.name
            try:
                shutil.copyfile(book, copy)
                wal = book.with_name(book.name + "-wal")
                if wal.is_file():
                    shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
                for contact in _read_book(copy):
                    contacts.setdefault((contact.email.lower(), normalize(contact.name)), contact)
            except (OSError, sqlite3.Error):
                continue
    named = {email for email, name in contacts if name}
    return [c for (email, name), c in contacts.items() if name or email not in named]


def _read_book(path: Path) -> list[Contact]:
    db = sqlite3.connect(path)
    try:
        cards: dict[str, dict[str, str]] = {}
        for card, name, value in db.execute("SELECT card, name, value FROM properties"):
            cards.setdefault(card, {})[name] = value or ""
    finally:
        db.close()
    contacts = []
    for props in cards.values():
        name = props.get("DisplayName") or " ".join(
            p for p in (props.get("FirstName"), props.get("LastName")) if p
        )
        try:
            popularity = int(props.get("PopularityIndex") or 0)
        except ValueError:
            popularity = 0
        emails = [props.get("PrimaryEmail", ""), props.get("SecondEmail", "")]
        emails += re.findall(r"^EMAIL[^:]*:(.+)$", props.get("_vCard", ""), re.MULTILINE)
        seen = set()
        for email in emails:
            email = email.strip()
            if EMAIL.fullmatch(email) and email.lower() not in seen:
                seen.add(email.lower())
                contacts.append(Contact(name.strip(), email, popularity))
    return contacts


def all_contacts() -> list[Contact]:
    profile = thunderbird_profile()
    return thunderbird_contacts(profile) if profile else []


def find_contacts(query: str, contacts: list[Contact], limit: int = 5) -> list[tuple[float, Contact]]:
    """Contacts matching a spoken name (approximate: « Arthur Pinel », « pinelle »), best first."""
    from aivoicecontrol.mcp_servers.apps import MIN_SCORE, score

    ranked = []
    for contact in contacts:
        local = re.sub(r"[._-]+", " ", contact.email.split("@")[0])
        s = max(score(query, contact.name), 0.95 * score(query, local), 0.9 * score(query, contact.email))
        if s >= MIN_SCORE:
            ranked.append((s, contact))
    ranked.sort(key=lambda sc: (-sc[0], -sc[1].popularity, sc[1].name))
    return ranked[:limit]
