"""Mail: contacts read from a fake Thunderbird profile, messages opened (never sent)."""

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol import contacts
from aivoicecontrol.mcp_servers import apps, mail


def make_book(path, cards, *, keep_open=False):
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE properties (card TEXT, name TEXT, value TEXT)")
    for card, props in cards.items():
        db.executemany("INSERT INTO properties VALUES (?, ?, ?)", [(card, k, v) for k, v in props.items()])
    db.commit()
    return db if keep_open else db.close()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / ".thunderbird"
    prof = home / "abcd.default-release"
    prof.mkdir(parents=True)
    (home / "profiles.ini").write_text(
        "[Profile1]\nName=old\nIsRelative=1\nPath=old\n\n[Profile0]\nName=default\nIsRelative=1\n"
        "Path=abcd.default-release\n\n[Install4F96D1932A9F858E]\nDefault=abcd.default-release\n",
        encoding="utf-8",
    )
    # left open: the last changes stay in the write-ahead log, as while Thunderbird runs
    jeanne = "BEGIN:VCARD\nEMAIL;TYPE=home:jeanne@example.org\nEND:VCARD"
    book = make_book(prof / "abook-1.sqlite", {
        "1": {"DisplayName": "Arthur Pinel", "PrimaryEmail": "arthur.pinel@example.com"},
        "2": {"FirstName": "Jeanne", "LastName": "Ravard", "_vCard": jeanne},
        "3": {"DisplayName": "Olivier Ravard", "PrimaryEmail": "olivier.ravard@example.com"},
        "4": {"DisplayName": "Pas d'adresse", "_vCard": "BEGIN:VCARD\nTEL:0600000000\nEND:VCARD"},
    }, keep_open=True)  # fmt: skip
    make_book(prof / "history.sqlite", {"9": {"PrimaryEmail": "inconnu@example.net"}})
    monkeypatch.setattr(contacts, "THUNDERBIRD_HOMES", [str(home)])
    yield prof
    book.close()


def test_contacts_of_the_thunderbird_profile(profile):
    assert contacts.thunderbird_profile() == profile
    found = {c.email: c.name for c in contacts.all_contacts()}
    assert found == {
        "arthur.pinel@example.com": "Arthur Pinel",
        "jeanne@example.org": "Jeanne Ravard",
        "olivier.ravard@example.com": "Olivier Ravard",
        "inconnu@example.net": "",
    }


def test_find_contact_tolerates_misheard_names(profile):
    assert (
        mail.find_contact("Arthur Pinelle") == "Contacts trouvés :\n- Arthur Pinel <arthur.pinel@example.com>"
    )
    assert "Olivier Ravard <olivier.ravard@example.com>" in mail.find_contact("olivier ravart")
    with pytest.raises(ToolError, match="aucun contact"):
        mail.find_contact("Zébulon")


def test_recipients_resolved_from_names(profile):
    book = contacts.all_contacts()
    assert mail.resolve("Arthur Pinel", book) == "arthur.pinel@example.com"
    assert mail.resolve("a.b@example.com", book) == "a.b@example.com"
    with pytest.raises(ToolError, match=r"plusieurs contacts possibles.*Ravard.*Ravard"):
        mail.resolve("Ravard", book)  # two people of the family: ask
    with pytest.raises(ToolError, match="mal transcrite"):
        mail.resolve("olivier.ravart.gmail.com", book)


def test_compose_opens_a_filled_message(profile, monkeypatch):
    launched = []
    launcher = profile / "tb.desktop"
    launcher.write_text("[Desktop Entry]\nType=Application\nName=Thunderbird\nExec=thunderbird %u\n")
    app = apps.App("net.thunderbird.Thunderbird.desktop", launcher, "Thunderbird")
    monkeypatch.setattr(apps, "generic_app", lambda query, installed, choices=None: app)
    monkeypatch.setattr(apps, "installed_apps", lambda: [app])
    monkeypatch.setattr(apps, "_detached", launched.append)
    monkeypatch.setattr(apps, "_window_ids", lambda: None)
    out = mail.compose_email(
        ["Arthur Pinel", "x@example.com"], "Réunion d'équipe", "Bonjour,\nà demain & merci"
    )
    assert out == (
        "Message ouvert dans Thunderbird pour arthur.pinel@example.com, x@example.com, non envoyé."
    )
    assert launched == [[  # the address as is: gio launch would make it « mailto:///… »
        "thunderbird",
        "mailto:arthur.pinel@example.com,x@example.com?subject=R%C3%A9union%20d%27%C3%A9quipe"
        "&body=Bonjour%2C%0A%C3%A0%20demain%20%26%20merci",
    ]]  # fmt: skip
    with pytest.raises(ToolError, match="aucun destinataire"):
        mail.compose_email([])


def test_launch_with_a_uri(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(apps, "_detached", launched.append)
    flatpak = tmp_path / "f.desktop"
    flatpak.write_text(
        "[Desktop Entry]\nName=TB\nExec=/usr/bin/flatpak run --file-forwarding org.tb @@u %u @@ --x=100%%\n"
    )
    apps.launch_with(apps.App("f", flatpak, "TB"), "mailto:a@b.fr")
    plain = tmp_path / "p.desktop"
    plain.write_text("[Desktop Entry]\nName=P\nExec=mail-app --name %c\n")
    apps.launch_with(apps.App("p", plain, "P"), "mailto:a@b.fr")
    assert launched == [
        ["/usr/bin/flatpak", "run", "--file-forwarding", "org.tb", "mailto:a@b.fr", "--x=100%"],
        ["mail-app", "--name", "mailto:a@b.fr"],
    ]
