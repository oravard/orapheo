"""Mail: contacts read from a fake Thunderbird profile, messages opened, sending simulated."""

import asyncio
import sqlite3
from pathlib import Path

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


@pytest.fixture(autouse=True)
def linux_launchers(monkeypatch):
    """Launchers read from .desktop files (Windows: test_windows_mail.py)."""
    monkeypatch.setattr(apps, "WINDOWS", False)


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
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: launched.append(cmd))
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
    monkeypatch.setattr(mail, "runtime_dir", lambda: profile / "run")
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
    # in a file: no quoting problem
    assert body.read_text(encoding="utf-8") == "Bonjour, voici l'avis d'Arthur."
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
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: launched.append(cmd))
    flatpak = tmp_path / "f.desktop"
    flatpak.write_text(
        "[Desktop Entry]\nName=TB\nExec=/usr/bin/flatpak run --file-forwarding org.tb @@u %u @@ --x=100%%\n"
    )
    apps.launch_with(apps.App("f", flatpak, "TB"), "mailto:a@b.fr")
    plain = tmp_path / "p.desktop"
    plain.write_text("[Desktop Entry]\nName=P\nExec=mail-app --name %c\n", encoding="utf-8")
    apps.launch_with(apps.App("p", plain, "P"), "mailto:a@b.fr")
    assert launched == [
        ["/usr/bin/flatpak", "run", "--file-forwarding", "org.tb", "mailto:a@b.fr", "--x=100%"],
        ["mail-app", "--name", "mailto:a@b.fr"],
    ]


# --- reading a message, replying to it ----------------------------------------------------------

from datetime import datetime  # noqa: E402

from aivoicecontrol import mailstore  # noqa: E402


def _mork(value: str) -> str:
    """A cell value written as Thunderbird does: « ) », « \\ » and « $ » escaped, UTF-8 as $XX."""
    out = []
    for ch in value:
        if ch in ")\\$":
            out.append("\\" + ch)
        elif ord(ch) > 127:
            out.append("".join(f"${b:02X}" for b in ch.encode()))
        else:
            out.append(ch)
    return "".join(out)


def make_folder(account, name, messages):
    """A folder as Thunderbird keeps it: a mailbox (« From » lines) and its Mork index giving
    where each message is (storeToken), its size and Message-ID. ``messages``: (date, sender,
    subject, flags, raw message, message-id written in the index)."""
    box, rows, offset = b"", [], 0
    for i, (date, sender, subject, flags, raw, mid) in enumerate(messages, 1):
        entry = b"From - Wed Dec 10 10:00:00 2026\n" + raw + b"\n"
        stamp = format(int(datetime.fromisoformat(date).timestamp()), "x")
        cells = {"82": sender, "81": subject, "86": stamp, "88": format(flags, "x"), "89": mid,
                 "8A": str(offset), "8B": format(len(entry), "x")}  # fmt: skip
        rows.append(f"[{i}" + "".join(f"(^{k}={_mork(v)})" for k, v in cells.items()) + "]")
        box += entry
        offset += len(entry)
    index = (
        '// <!-- <mdb:mork:z v="1.4"/> -->\n< <(a=c)> // (f=iso-8859-1)\n'
        "  (80=ns:msg:db:row:scope:msgs:all)(81=subject)(82=sender)(86=date)(88=flags)\n"
        "  (89=message-id)(8A=storeToken)(8B=offlineMsgSize)(96=ns:msg:db:table:kind:msgs)>\n"
        "{1:^80 {(k^96:c)(s=9)}\n  " + "\n  ".join(rows) + "}\n"
    )
    account.mkdir(parents=True, exist_ok=True)
    (account / f"{name}.msf").write_text(index, encoding="latin-1")
    (account / name).write_bytes(box)


GERARD = b"""From: Olivier Ravard <olivier.ravard@example.com>
To: =?utf-8?q?G=C3=A9rard?= <olivier.ravard@example.com>
Subject: =?utf-8?q?Sortie_au_mus=C3=A9e_=3A_deux_questions?=
Date: Thu, 10 Dec 2026 09:30:00 +0100
Message-ID: <g1@example.com>
Content-Type: text/plain; charset=utf-8

Bonjour,

Combien d'=C3=A9l=C3=A8ves viendront ? Le car est-il r=C3=A9serv=C3=A9 ?
Bien =C3=A0 toi, G=C3=A9rard
(sign=C3=A9 aussi Olivier Ravard)
""".replace(
    b"Content-Type: text/plain; charset=utf-8",
    b"Content-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: quoted-printable",
)

ARTHUR = b"""From: Arthur Pinel <arthur.pinel@example.com>
To: Olivier Ravard <olivier.ravard@example.com>, Jeanne <jeanne@example.org>
Subject: Planning
Date: Wed, 09 Dec 2026 18:00:00 +0100
Message-ID: <a1@example.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="X"

--X
Content-Type: multipart/alternative; boundary="Y"

--Y
Content-Type: text/plain; charset=utf-8


--Y
Content-Type: text/html; charset=utf-8

<html><head><style>p{color:red}</style></head><body><div>Voici le <b>planning</b>.</div>
<ul><li>lundi</li><li>mardi</li></ul><a href="https://example.com/p">le lien</a>
<blockquote>ancien message</blockquote></body></html>
--Y--
--X
Content-Type: application/pdf; name="planning.pdf"
Content-Disposition: attachment; filename="planning.pdf"
Content-Transfer-Encoding: base64

JVBERg==
--X--
"""


@pytest.fixture
def inbox(profile, monkeypatch):
    account = profile / "ImapMail" / "imap.example.com"
    arthur, olivier = "Arthur Pinel <arthur.pinel@example.com>", "Olivier Ravard <olivier.ravard@example.com>"
    make_folder(account, "INBOX", [
        ("2026-12-09 18:00", arthur, "Planning", 0x81, ARTHUR, "a1@example.com"),
        ("2026-12-10 09:30", olivier, "Sortie au musée : deux questions", 0x80, GERARD, "g1@example.com"),
        ("2026-12-08 08:00", arthur, "Pas ici", 0x1, b"", "x@example.com"),  # not on this computer
    ])  # fmt: skip
    (profile / "prefs.js").write_text(
        'user_pref("mail.identity.id1.fullName", "Olivier Ravard");\n'
        'user_pref("mail.identity.id1.useremail", "olivier.ravard@example.com");\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mail, "thunderbird_profile", lambda: profile)
    return account


def test_read_the_last_mail_of_a_contact(inbox):
    out = mail.read_email(sender="Gérard")
    assert out == (
        "Message de Gérard, reçu le 10/12/2026 à 09:30 (non lu)\n"  # the contact so called, not the user
        "Objet : Sortie au musée : deux questions\n"
        "\n"
        "Bonjour,\n\nCombien d'élèves viendront ? Le car est-il réservé ?\nBien à toi, Gérard\n"
        "(signé aussi l'utilisateur)"  # the user's name never goes to the model
    )
    mine = mail.read_email()  # the most recent one, the sender not asked for: the user's own address
    assert mine.startswith("Message de vous-même (votre propre adresse), reçu le 10/12/2026")
    assert mail.read_email(unread_only=True) == mine


def test_read_an_html_mail_with_an_attachment(inbox):
    out = mail.read_email(sender="arthur pinelle")  # misheard name: still him
    assert out == (
        "Message de Arthur Pinel, reçu le 9/12/2026 à 18:00\n"
        "Objet : Planning\n"
        "À : vous, Jeanne\n"  # someone else received it too: said (reply to all?)
        "Pièces jointes : planning.pdf\n"
        "\n"
        "Voici le planning.\n\n- lundi\n- mardi\n\nle lien (https://example.com/p)\n\n> ancien message"
    )
    assert mail.read_email(subject="planning") == out
    assert mail.read_email(rank=2) == out


def test_attachment_saved_from_thunderbird_s_copy_never_replacing(inbox, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    downloads = tmp_path / "Téléchargements"
    downloads.mkdir()
    (tmp_path / ".config").mkdir(exist_ok=True)
    (tmp_path / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    out = mail.save_attachment(sender="Arthur")
    assert out == "Enregistré :\n- ~/Téléchargements/planning.pdf"
    assert (downloads / "planning.pdf").read_bytes() == b"%PDF"
    assert mail.save_attachment(subject="planning", names=["planning"]).endswith("planning (2).pdf")
    (tmp_path / "Documents").mkdir()
    assert mail.save_attachment(sender="Arthur", destination="~/Documents").endswith(
        "~/Documents/planning.pdf"
    )
    with pytest.raises(ToolError, match=r"aucune pièce jointe « devis » ; ce message a : planning\.pdf"):
        mail.save_attachment(sender="Arthur", names=["devis"])
    with pytest.raises(ToolError, match="dossier introuvable"):
        mail.save_attachment(sender="Arthur", destination="~/Classement")
    with pytest.raises(ToolError, match="pas de pièce jointe"):
        mail.save_attachment(sender="Gérard")
    with pytest.raises(ToolError, match="hors du dossier personnel"):
        mail.save_attachment(sender="Arthur", destination="/tmp")


def test_attachment_names_made_harmless():
    assert mail._safe_name("../../.bashrc") == "_.._.bashrc"
    assert mail._safe_name(".cache") == "cache"
    assert mail._safe_name("a/b:c.pdf") == "a_b_c.pdf"


def test_the_message_meant(inbox):
    with pytest.raises(ToolError, match="aucun message de « Zébulon »"):
        mail.read_email(sender="Zébulon")
    with pytest.raises(ToolError, match="aucun message dont l'objet contient « vacances »"):
        mail.read_email(subject="vacances")
    with pytest.raises(ToolError, match=r"illisible : message non téléchargé.*read_window"):
        mail.read_email(subject="pas ici")  # not on this computer
    with pytest.raises(ToolError, match="aucun message de « Arthur » non lu"):
        mail.read_email(sender="Arthur", unread_only=True)


def test_the_index_behind_the_mailbox(inbox):
    box = inbox / "INBOX"
    box.write_bytes(box.read_bytes().replace(b"g1@example.com", b"zz@example.com"))
    with pytest.raises(ToolError, match="pas encore à jour"):  # never another message's text
        mail.read_email(sender="Gérard")


def test_reply_opens_the_message_then_its_answer(inbox, monkeypatch):
    windows = [tb("1", "Courrier entrant - Thunderbird", True)]
    launched, pressed = [], []
    launcher = inbox / "tb.desktop"
    launcher.write_text("[Desktop Entry]\nType=Application\nName=Thunderbird\nExec=thunderbird %u\n")
    app = apps.App("net.thunderbird.Thunderbird.desktop", launcher, "Thunderbird")
    monkeypatch.setattr(apps, "generic_app", lambda query, installed, choices=None: app)
    monkeypatch.setattr(apps, "installed_apps", lambda: [app])
    monkeypatch.setattr(apps, "_window_ids", lambda: {w.id for w in windows})

    def launch(cmd, app=None, env=None):  # Thunderbird shows the message in a tab of its window
        launched.append(cmd)
        windows[0] = tb("1", "Sortie au musée : deux questions - Mozilla Thunderbird", True)

    def press(keys):
        pressed.append(keys)
        windows[0] = tb("1", windows[0].title)
        windows.append(tb("2", "Rédaction : Re: Sortie au musée : deux questions - Thunderbird", True))

    monkeypatch.setattr(apps, "_detached", launch)
    monkeypatch.setattr(wayland, "list_windows", lambda: list(windows))
    monkeypatch.setattr(wayland, "front_window", lambda: next(w for w in windows if w.active))
    monkeypatch.setattr(mail.keyboard, "press", press)
    out = asyncio.run(mail.reply_email(sender="Gérard"))
    assert launched == [["thunderbird", "mid:g1@example.com"]]
    assert pressed == ["ctrl+r"]
    assert out.startswith(
        "Réponse au message de Gérard « Sortie au musée : deux questions » (10/12/2026 à 09:30) ouverte : "
        "fenêtre « Rédaction : Re: Sortie au musée"
    )


def _thunderbird(inbox, monkeypatch, windows, launched):
    launcher = inbox / "tb.desktop"
    launcher.write_text("[Desktop Entry]\nType=Application\nName=Thunderbird\nExec=thunderbird %u\n")
    app = apps.App("net.thunderbird.Thunderbird.desktop", launcher, "Thunderbird")
    monkeypatch.setattr(apps, "generic_app", lambda query, installed, choices=None: app)
    monkeypatch.setattr(apps, "installed_apps", lambda: [app])
    monkeypatch.setattr(apps, "_window_ids", lambda: {w.id for w in windows})

    def launch(cmd, app=None, env=None):  # Thunderbird shows the message in a tab of its window
        launched.append(cmd)
        windows[0] = tb("1", "Sortie au musée : deux questions - Mozilla Thunderbird", True)
        windows[1:] = [tb(w.id, w.title) for w in windows[1:]]

    monkeypatch.setattr(apps, "_detached", launch)
    monkeypatch.setattr(wayland, "list_windows", lambda: list(windows))
    monkeypatch.setattr(wayland, "front_window", lambda: next((w for w in windows if w.active), None))


def test_reply_already_open_is_taken_again(inbox, monkeypatch):
    """A request said twice, or an answer's window come late: never a second answer."""
    windows = [
        tb("1", "Courrier entrant - Thunderbird", True),
        tb("2", "Rédaction : Re: Sortie au musée : deux questions - Thunderbird"),
    ]
    launched, pressed = [], []
    _thunderbird(inbox, monkeypatch, windows, launched)

    def activate(window_id):
        windows[:] = [tb(w.id, w.title, w.id == window_id) for w in windows]

    monkeypatch.setattr(wayland, "activate", activate)
    monkeypatch.setattr(mail.keyboard, "press", pressed.append)
    out = asyncio.run(mail.reply_email(sender="Gérard"))
    assert launched == [] and pressed == []
    assert "était déjà ouverte" in out and "aucune autre ouverte" in out
    assert wayland.front_window().id == "2"


def test_reply_window_late(inbox, monkeypatch):
    """ctrl+r pressed, no answer's window in time: the model must not open another one."""
    windows = [tb("1", "Courrier entrant - Thunderbird", True)]
    launched, pressed = [], []
    _thunderbird(inbox, monkeypatch, windows, launched)
    monkeypatch.setattr(mail.keyboard, "press", pressed.append)
    monkeypatch.setattr(mail, "REPLY_WAIT_S", 1.0)
    with pytest.raises(ToolError, match=r"pas apparue après 1 s.*NE PAS cliquer « Répondre »"):
        asyncio.run(mail.reply_email(sender="Gérard"))
    assert pressed == ["ctrl+r"]


def test_reply_never_answers_another_message(inbox, monkeypatch):
    """The message does not show (not found by Thunderbird): no ctrl+r, it would answer the
    message selected in the list."""
    windows = [tb("1", "Courrier entrant - Thunderbird", True)]
    pressed = []
    launcher = inbox / "tb.desktop"
    launcher.write_text("[Desktop Entry]\nType=Application\nName=Thunderbird\nExec=thunderbird %u\n")
    app = apps.App("net.thunderbird.Thunderbird.desktop", launcher, "Thunderbird")
    monkeypatch.setattr(apps, "generic_app", lambda query, installed, choices=None: app)
    monkeypatch.setattr(apps, "installed_apps", lambda: [app])
    monkeypatch.setattr(apps, "_window_ids", lambda: {"1"})
    monkeypatch.setattr(apps, "_detached", lambda cmd, app=None, env=None: windows.append(tb("9", "", True)))
    monkeypatch.setattr(wayland, "list_windows", lambda: list(windows))
    monkeypatch.setattr(mail.keyboard, "press", pressed.append)
    monkeypatch.setattr(mail, "SHOWN_WAIT_S", 2.0)
    with pytest.raises(ToolError, match="n'a pas affiché le message"):
        asyncio.run(mail.reply_email(subject="musée"))
    assert pressed == []


def test_html_text():
    assert mailstore.html_text("<p>Un&nbsp;<i>mot</i></p><p>Deux<br>trois</p><script>x()</script>") == (
        "Un mot\n\nDeux\ntrois"
    )
    assert mailstore.html_text('<a href="https://a.fr/">https://a.fr</a>') == "https://a.fr"  # not twice
    gmail = (
        "<div>Bonjour,</div><div><br></div><div>ligne 1</div><div>ligne 2</div>"
        "<blockquote><div>cité</div></blockquote>"
    )
    assert mailstore.html_text(gmail) == "Bonjour,\n\nligne 1\nligne 2\n\n> cité"


def test_a_message_just_arrived(profile, monkeypatch):
    """Thunderbird has written it at the end of the mailbox, its index does not place it yet
    (seen live: still not 3 min after); a later reply names it in its headers: never taken."""
    new = (
        b"From: Arthur Pinel <arthur.pinel@example.com>\nSubject: Car\nMessage-ID: <n1@example.com>\n"
        b"Content-Type: text/plain; charset=utf-8; format=flowed\n\n"
        b"Le car est r\xc3\xa9serv\xc3\xa9 pour 8 h 30, \nvenez \xc3\xa0 l'heure.\n\n-- \nArthur\n"
    )
    reply = b"From: Jeanne <jeanne@example.org>\nSubject: Re: Car\nMessage-ID: <r1@example.com>\n" \
        b"In-Reply-To: <n1@example.com>\nReferences: <n1@example.com>\n\nMerci.\n"  # fmt: skip
    account = profile / "ImapMail" / "imap.example.com"
    make_folder(account, "INBOX", [
        ("2026-12-11 10:35", "Arthur Pinel <arthur.pinel@example.com>", "Car", 0x0, new, "n1@example.com"),
        ("2026-12-11 10:40", "Jeanne <jeanne@example.org>", "Re: Car", 0x80, reply, "r1@example.com"),
    ])  # fmt: skip
    monkeypatch.setattr(mail, "thunderbird_profile", lambda: profile)
    out = mail.read_email(sender="Arthur")
    assert out.endswith("\n\nLe car est réservé pour 8 h 30, venez à l'heure.\n\n--\nArthur")  # one line
    box = account / "INBOX"
    box.write_bytes(
        box.read_bytes().replace(b"Message-ID: <n1@example.com>", b"Message-ID: <zz@example.com>")
    )
    with pytest.raises(ToolError, match="non téléchargé"):  # only the reply names it now
        mail.read_email(sender="Arthur")


def test_thunderbird_is_the_mail_application_unless_another_is_chosen(monkeypatch):
    bird = apps.App("D78BF5DD33499EC2", Path("."), "Thunderbird")  # Windows: a Start menu id
    other = apps.App("outlook", Path("."), "Outlook")
    choices = {}
    monkeypatch.setattr(apps, "installed_apps", lambda: [other, bird])
    monkeypatch.setattr(mail, "desktop_settings", lambda: type("S", (), {"apps": choices})())
    monkeypatch.setattr(apps, "generic_app", lambda query, installed, chosen=None: other)
    assert mail._mail_app() is bird  # the system's would be Outlook: sending needs Thunderbird
    choices["mail"] = "outlook"
    assert mail._mail_app() is other  # the user's choice
