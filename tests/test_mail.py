"""Mail: contacts read from a fake Thunderbird profile, messages opened, sending simulated."""

import asyncio
import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol import contacts
from aivoicecontrol.desktop import wayland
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
        "5": {"DisplayName": "Gérard", "PrimaryEmail": "olivier.ravard@example.com"},  # same address
    }, keep_open=True)  # fmt: skip
    make_book(prof / "history.sqlite", {"9": {"PrimaryEmail": "inconnu@example.net"}})
    monkeypatch.setattr(contacts, "THUNDERBIRD_HOMES", [str(home)])
    yield prof
    book.close()


def test_contacts_of_the_thunderbird_profile(profile):
    assert contacts.thunderbird_profile() == profile
    found = {(c.email, c.name) for c in contacts.all_contacts()}
    assert found == {
        ("arthur.pinel@example.com", "Arthur Pinel"),
        ("jeanne@example.org", "Jeanne Ravard"),
        ("olivier.ravard@example.com", "Olivier Ravard"),
        ("olivier.ravard@example.com", "Gérard"),  # one address, two names: both kept
        ("inconnu@example.net", ""),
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
    assert mail.resolve("Gérard", book) == "olivier.ravard@example.com"  # address shared with another name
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
    launched.clear()
    report = profile / "Compte rendu (corrigé).pdf"
    report.write_bytes(b"%PDF")
    monkeypatch.setattr(mail, "user_runtime_path", lambda name: profile / "run")
    out = mail.compose_email(
        ["Gérard"], "Compte rendu", "Bonjour, voici l'avis d'Arthur.", attachments=[str(report)]
    )
    assert out == (
        "Message ouvert dans Thunderbird pour olivier.ravard@example.com, pièce(s) jointe(s) : "
        "Compte rendu (corrigé).pdf, non envoyé."
    )
    [[program, option, fields]] = launched  # attachments: Thunderbird's own command line
    body = next((profile / "run" / "mail").glob("body-*.txt"))
    assert (program, option) == ("thunderbird", "-compose")
    assert fields == (
        "to='olivier.ravard@example.com',subject='Compte rendu',"
        f"message='{body}',attachment='{report.as_uri()}'"
    )
    assert body.read_text() == "Bonjour, voici l'avis d'Arthur."  # in a file: no quoting problem
    with pytest.raises(ToolError, match="pièce jointe introuvable"):
        mail.compose_email(["Gérard"], "x", "y", attachments=["~/nulle/part.pdf"])


def tb(id_, title, active=False):
    return wayland.Window(id_, title, "net.thunderbird.Thunderbird", {wayland.ACTIVATED} if active else set())


def test_the_writing_window_meant():
    main = tb("1", "Courrier entrant - Thunderbird")
    museum = tb("2", "Rédaction : Sortie au musée - Thunderbird")
    other = tb("3", "Rédaction : (pas de sujet) - Thunderbird", active=True)
    editor = wayland.Window("4", "Rédaction : notes", "org.gnome.TextEditor")
    assert mail.draft_subject(museum.title) == "Sortie au musée"
    assert mail.draft_subject("Write: Re: bilan - Mozilla Thunderbird") == "Re: bilan"
    assert mail.compose_window([main, museum, editor], None) is museum  # the only one
    assert mail.compose_window([main, museum, other], None) is other  # the one in front
    assert mail.compose_window([main, museum, other], "musée") is museum  # the one named
    real = tb("6", "Rédaction\u00a0: Sortie au musée - Thunderbird")  # as Thunderbird writes it
    assert mail.compose_window([real, other], "Rédaction : Sortie au musée - Thunderbird") is real
    assert mail.draft_subject(real.title) == "Sortie au musée"
    with pytest.raises(ToolError, match="aucun message en cours de rédaction nommé « bilan »"):
        mail.compose_window([main, museum, other], "bilan")
    with pytest.raises(ToolError, match="aucun message en cours de rédaction dans Thunderbird"):
        mail.compose_window([main, editor], None)
    with pytest.raises(ToolError, match="plusieurs messages"):
        mail.compose_window([main, museum, tb("5", "Rédaction : test - Thunderbird")], None)


def test_send_the_open_message(monkeypatch):
    windows = [
        tb("1", "Courrier entrant - Thunderbird"),
        tb("2", "Rédaction : Sortie au musée - Thunderbird", True),
    ]
    pressed, activated = [], []

    def press(keys):
        pressed.append(keys)
        if keys == "ctrl+Entrée":  # sent: Thunderbird closes the writing window
            windows.pop()

    monkeypatch.setattr(wayland, "list_windows", lambda: list(windows))
    monkeypatch.setattr(wayland, "activate", activated.append)
    monkeypatch.setattr(wayland, "front_window", lambda: windows[-1])
    monkeypatch.setattr(mail.keyboard, "press", press)
    monkeypatch.setattr(mail, "thunderbird_profile", lambda: None)
    out = asyncio.run(mail.send_open_email())
    assert (
        out
        == "Message « Sortie au musée » envoyé (Thunderbird a fermé la fenêtre de rédaction après l'envoi)."
    )
    assert (activated, pressed) == (["2"], ["ctrl+Entrée"])
    with pytest.raises(ToolError, match="aucun message en cours de rédaction"):
        asyncio.run(mail.send_open_email())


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
