"""Gmail in the browser (gmailweb.py, PLAN 3.19): the pages read, and the mail tools using them.

The pages are accessibility trees captured from Firefox on a test account (December 2026), names
and addresses replaced: tests/gmail_pages/*.json.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from datetime import datetime
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from orapheo import gmailweb as g
from orapheo.contacts import Contact
from orapheo.desktop.atspi import SELECTED, SHOWING, AppWindow, Node

PAGES = Path(__file__).parent / "gmail_pages"
ACCOUNT = "camille.essai@gmail.com"
_refs = itertools.count()


def page(name: str) -> Node:
    bus = "uia" if name.startswith("win_") else ":1.1"  # read through UI Automation (Chrome)

    def build(d: dict) -> Node:
        node = Node(
            (bus, f"/{next(_refs)}"),
            role=d["role"],
            name=d["name"],
            states=d["states"],
            interfaces=["org.a11y.atspi." + i for i in d["interfaces"]],
            text=d["text"],
            actions=d["actions"],
            in_document=d.get("in_document", False),
        )
        node.children = [build(c) for c in d["children"]]
        return node

    return build(json.loads((PAGES / f"{name}.json").read_text(encoding="utf-8")))


# --- pages --------------------------------------------------------------------------------------


def test_inbox_lines_read_from_a_tab_in_the_background():
    inbox = page("inbox_bg")
    found = g.rows(inbox)
    assert [r.subject for r in found] == ["Sonde 3.19 pièce jointe", "Sonde 3.19 envoi", "test"]
    first = found[0]
    assert first.unread and first.senders == "moi" and first.attachments == ["Fiche de sortie.odt"]
    assert first.date == datetime(2026, 12, 14, 20, 9) and first.snippet == "Avec la fiche."
    assert first.link is not None
    assert [r.unread for r in found] == [True, False, False]
    assert found[1].senders == "moi (2)" and found[2].senders == "moi, Gérard (2)"
    assert (
        first.line(unread_mark=True)
        == "- 14/12 20:09 · moi · Sonde 3.19 pièce jointe (pièce jointe) (non lu)"
    )
    assert found[1].line(unread_mark=True) == "- 14/12 20:07 · moi (2) · Sonde 3.19 envoi"


def test_side_menu_gives_unread_count_account_and_labels():
    inbox = page("inbox_bg")
    assert g.unread_count(inbox) == 1
    assert g.own_identity(inbox) == ("Camille Essai", ACCOUNT)
    assert g.folder_labels(inbox) == [
        "Boîte de réception", "Messages suivis", "En attente", "Messages envoyés", "Brouillons", "Achats",
    ]  # fmt: skip
    assert not g.is_empty_list(inbox)


def test_search_results_lose_the_folder_named_before_the_subject():
    found = g.rows(page("search"))
    assert [r.subject for r in found] == ["Sonde 3.19 pièce jointe", "Sonde 3.19 envoi"]


def test_empty_label_said_so():
    empty = page("label_empty")
    assert g.rows(empty) == [] and g.is_empty_list(empty)


def test_conversation_messages_in_order_with_their_text():
    thread = page("thread")
    found = g.messages(thread)
    assert [(m.sender, m.address, m.when, m.shown) for m in found] == [
        ("Camille Essai", ACCOUNT, "20:06", True),
        ("Camille Essai", ACCOUNT, "20:07", True),
    ]
    assert found[0].text == "Bonjour,\n\nceci est un essai à 10 €.\nCamille"
    assert found[1].text == "Réponse de sonde : ça marche, à bientôt."
    assert g.reply_button(thread, everyone=False) is not None
    assert g.reply_button(thread, everyone=True) is None  # one correspondent: no « Répondre à tous »
    assert g.composes(thread) == []


def _n(role: str, name: str = "", text: str = "", *children: Node) -> Node:
    return Node((":1.1", f"/{next(_refs)}"), role=role, name=name, text=text, children=list(children))


def test_message_with_an_attachment_read_without_gmail_s_own_words():
    """As read live: the date's cell is inside one also holding « Pièces jointes » and « Non
    suivi »; under the text, Gmail's attachments block (its count, « Analysé par Gmail », the
    previews: the files' names are listed apart)."""
    when = "lun. 14 déc. 20:08 (il y a 11 heures)"
    head = _n(
        "table", "", "",
        _n("table row", "", "",
           _n("table cell", f"Camille Essai {ACCOUNT}", "", _n("heading", f"Camille Essai {ACCOUNT}")),
           _n("table cell", "Pièces jointes lun. 14 déc. 20:08 (il y a 11 heures) Non suivi", "",
              _n("image", "Pièces jointes"),
              _n("table cell", when, when),
              _n("check box", "Non suivi")),
           _n("table cell", "Répondre", "", _n("button", "Répondre"))),
    )  # fmt: skip
    block = _n(
        "section", "", "",
        _n("section", "", " Une\xa0pièce jointe"),
        _n("section", "", "\xa0\xa0•\xa0\xa0Analysé par Gmail"),
        _n("image", "Analyse des pièces jointes dans Gmail"),
        _n("button", "Ajouter à Drive", "", _n("section", "", "Ajouter à Drive")),
        _n("link", "Prévisualiser la pièce jointe Fiche.odt", "",
           _n("section", "", "Prévisualiser la pièce jointe Fiche.odt")),
    )  # fmt: skip
    item = _n("list item", "", "", head, _n("section", "", "", _n("section", "", "Avec la fiche."), block))
    (message,) = g.messages(_n("document web", "", "", item))
    assert (message.sender, message.when) == ("Camille Essai", "lun. 14 déc. 20:08")
    assert message.text == "Avec la fiche."


def test_gmail_s_sending_notice_is_not_an_answer():
    page_ = _n(
        "document web", "", "",
        _n("alert", "", "", _n("section", "", "Envoi…"), _n("button", "Annuler", "", _n("section", "", "x"))),
        _n("alert", "", "", _n("section", "", "Envoi en cours…")),
    )  # fmt: skip
    assert g._alerts(page_) == []
    refused = _n("document web", "", "", _n("alert", "", "", _n("section", "", "Adresse « x » non reconnue")))
    assert g._alerts(refused) == ["Adresse « x » non reconnue"]


def test_contacts_search_page():
    assert g.contacts(page("contacts")) == [Contact("Gérard Martin", "gerard.martin@gmail.com")]


def test_message_being_written_named_by_its_subject():
    compose = page("compose_suggest")
    found = g.composes(compose)
    assert [c.name for c in found] == ["Capture"]
    assert g.body_field(found[0]).name == "Corps du message"
    assert g.composes(page("inbox_bg")) == []


def test_dates_of_gmail_lists():
    assert g.parse_date("lun. 14 déc. 2026 20:09") == datetime(2026, 12, 14, 20, 9)
    assert g.parse_date("ven. 1 août 2025 08:05") == datetime(2025, 8, 1, 8, 5)
    assert g.parse_date("14 févr. 2026, 18:54") == datetime(2026, 2, 14, 18, 54)
    assert g.parse_date("20:09") is None


# --- folders, searches, addresses ----------------------------------------------------------------


def test_folders_by_their_usual_names():
    labels = ["Boîte de réception", "Achats", "Mes factures"]
    assert g.find_folder(None, labels) is g.INBOX
    assert g.find_folder("boîte de réception", labels) is g.INBOX
    assert g.find_folder("Envoyés", labels).fragment == "sent"
    assert g.find_folder("la corbeille", labels).search == "in:trash"
    achats = g.find_folder("achats", labels)
    assert (achats.fragment, achats.search, achats.titles) == ("label/Achats", "label:achats", ('"Achats"',))
    assert g.find_folder("factures", labels).search == "label:mes-factures"
    assert g.find_folder("Vacances", labels) is None


def test_search_query_and_its_address():
    query = g.search_query("Gérard Martin", "sortie musée", g.INBOX, unread_only=True)
    assert query == "in:inbox from:(Gérard Martin) subject:(sortie musée) is:unread"
    assert g.search_fragment("in:inbox is:unread") == "search/in%3Ainbox%20is%3Aunread"
    assert g.search_query(None, None, g.find_folder("tous", []), False) == ""


def test_new_message_address_carries_the_fields():
    gmail = g.Gmail(ACCOUNT, open_url=lambda url: None)
    base = "https://mail.google.com/mail/u/1/"
    url = g.compose_url(base, ["a@x.fr", "b@y.fr"], [], "Sortie & musée", "Bonjour,\nÀ demain")
    assert url == (
        f"{base}?view=cm&fs=1&to=a@x.fr,b@y.fr&su=Sortie%20%26%20mus%C3%A9e&body=Bonjour%2C%0A%C3%80%20demain"
    )
    assert gmail.url("inbox") == f"https://mail.google.com/mail/?authuser={ACCOUNT}#inbox"
    assert g.compose_url(g.GMAIL.format(account=ACCOUNT), [], [], "", "x").endswith(
        "authuser=" + ACCOUNT + "&view=cm&fs=1&body=x"
    )
    assert gmail.url("sent", base) == f"{base}#sent"
    assert g.GMAIL_AT.match(f"{base}#inbox/FMfcg").group(1) == "1"


def test_titles_of_the_account_s_pages():
    title = f"Boîte de réception (2) - {ACCOUNT} - Gmail"
    assert g.gmail_title(title, ACCOUNT) and g.gmail_title(title, ACCOUNT.upper())
    assert not g.gmail_title("Boîte de réception (2) - autre@gmail.com - Gmail", ACCOUNT)
    assert g.page_title(title, ACCOUNT) == "Boîte de réception (2)"
    assert g.is_compose_title(g.page_title(f"Nouveau message - {ACCOUNT} - Gmail", ACCOUNT))


def _place(title: str, *, shown: bool = False, tab: bool = True) -> g.Place:
    window = AppWindow("Firefox", f"{title} — Mozilla Firefox", (":1.2", "/w"), active=False)
    document = Node((":1.2", f"/d{next(_refs)}"), role="document web", name=title)
    page_tab = Node((":1.2", f"/t{next(_refs)}"), role="page tab", name=title) if tab else None
    if shown:
        document.states |= 1 << SHOWING
        if page_tab is not None:
            page_tab.states |= 1 << SELECTED
    return g.Place(window, document, page_tab)


def test_gmail_tab_chosen_shown_first_never_a_message_s_own_tab():
    other = _place("Reptiles — Wikipédia", shown=True)
    inbox = _place(f"Boîte de réception (1) - {ACCOUNT} - Gmail")
    thread = _place(f"test - {ACCOUNT} - Gmail", shown=True)
    compose = _place(f"Nouveau message - {ACCOUNT} - Gmail", shown=True)
    someone = _place("Boîte de réception - autre@gmail.com - Gmail")
    assert g.gmail_places([other, inbox, compose, someone], ACCOUNT) == [inbox]
    assert g.gmail_places([inbox, thread], ACCOUNT) == [thread, inbox]
    assert not g.login_shown([other, inbox])
    assert g.login_shown([_place("Connexion - Comptes Google")])


def test_list_page_accepted_once_the_search_typed_is_the_one_shown():
    search = page("search")
    place = _place(f"Résultats de recherche - {ACCOUNT} - Gmail", shown=True)
    field = next(n for n in g.walk(search) if n.role == "entry" and n.name == "Rechercher dans les messages")
    field.text = "subject:sonde"
    assert g._accept_list(None, "subject:sonde")(place, search)
    assert not g._accept_list(None, "is:unread")(place, search)  # the previous search, still shown
    inbox = _place(f"Boîte de réception (1) - {ACCOUNT} - Gmail")
    assert g._accept_list(g.INBOX, None)(inbox, page("inbox_bg"))
    assert not g._accept_list(g.find_folder("achats", ["Achats"]), None)(inbox, page("inbox_bg"))


# --- the mail tools with Gmail -----------------------------------------------------------------


@pytest.fixture
def with_gmail(monkeypatch):
    from orapheo.mcp_servers import mail

    gmail = g.Gmail(ACCOUNT, open_url=lambda url: None)
    monkeypatch.setattr(mail, "_gmail", lambda: gmail)
    mail.went_home = []

    async def back_home(gmail_):
        mail.went_home.append(gmail_)

    monkeypatch.setattr(g, "back_home", back_home)
    return mail


class _Ctx:
    """A tool call's context: with the user's request, or replayed by a scheduled task."""

    def __init__(self, request: str | None) -> None:
        from orapheo.agent.tools import REQUEST_META

        meta = {REQUEST_META: request} if request else {}
        self.request_context = type("R", (), {"meta": meta})()


def test_watch_never_takes_the_screen_unread_count_when_the_inbox_is_not_shown(with_gmail, monkeypatch):
    mail = with_gmail
    calls = []

    async def watch(gmail):
        calls.append("watch")
        return 3, None, page("thread")

    async def listing(*args):
        raise AssertionError("a watch must not drive Gmail's tab")

    monkeypatch.setattr(g, "watch_rows", watch)
    monkeypatch.setattr(g, "list_rows", listing)
    out = mail.list_emails(unread_only=True, ctx=_Ctx(None))
    assert out == "Messages non lus (boîte de réception) :\n- 3 message(s) non lu(s)"
    assert calls == ["watch"]


def test_watch_lists_the_inbox_lines_when_the_tab_shows_them(with_gmail, monkeypatch):
    mail = with_gmail
    inbox = page("inbox_bg")

    async def watch(gmail):
        return 1, g.rows(inbox), inbox

    monkeypatch.setattr(g, "watch_rows", watch)
    out = mail.list_emails(unread_only=True, ctx=_Ctx(None))
    assert out.splitlines() == [
        "Messages non lus les plus récents (boîte de réception, Gmail) :",
        "- 14/12 20:09 · moi · Sonde 3.19 pièce jointe (pièce jointe)",
    ]
    with pytest.raises(ToolError, match="seule la boîte de réception"):
        mail.list_emails(folder="Achats", ctx=_Ctx(None))


def test_list_asked_by_the_user_shows_the_folder(with_gmail, monkeypatch):
    mail = with_gmail
    inbox = page("inbox_bg")
    asked = []

    async def listing(gmail, folder, unread_only):
        asked.append((folder, unread_only))
        return g.INBOX, g.rows(inbox), inbox

    monkeypatch.setattr(g, "list_rows", listing)
    out = mail.list_emails(count=2, ctx=_Ctx("r1"))
    assert asked == [(None, False)]
    assert len(mail.went_home) == 1
    assert out.splitlines() == [
        "Messages les plus récents (boîte de réception, Gmail) :",
        "- 14/12 20:09 · moi · Sonde 3.19 pièce jointe (pièce jointe) (non lu)",
        "- 14/12 20:07 · moi (2) · Sonde 3.19 envoi",
    ]


def test_read_email_gives_the_last_message_and_the_earlier_ones_shortly(with_gmail, monkeypatch):
    mail = with_gmail
    thread = page("thread")
    row = g.Row(True, "moi (2)", "Sonde 3.19 envoi", "", None)
    place = _place(f"Sonde 3.19 envoi - {ACCOUNT} - Gmail", shown=True)

    async def opened(gmail, sender, subject, folder, unread_only, rank):
        assert (sender, rank) == ("Camille", 1)
        return row, g.Shown(place, thread, None)

    kept = []

    async def keep_unread(gmail, shown):
        kept.append(shown.tree)
        return True

    monkeypatch.setattr(g, "open_conversation", opened)
    monkeypatch.setattr(g, "keep_unread", keep_unread)
    out = mail.read_email(sender="Camille")
    lines = out.splitlines()
    assert kept == [thread]  # unread before: marked unread again (Gmail marks it read on opening)
    assert lines[0] == "Message de l'utilisateur <votre adresse>, reçu 20:07 (non lu, laissé non lu)"
    assert lines[1] == "Objet : Sonde 3.19 envoi"
    assert lines[2] == "Conversation de 2 messages ; les précédents :"
    # the account's full name is hidden, not a first name alone (as with Thunderbird)
    assert lines[3] == "- l'utilisateur, 20:06 : Bonjour, ceci est un essai à 10 €. Camille"
    assert lines[-1] == "Réponse de sonde : ça marche, à bientôt."
    assert len(mail.went_home) == 1

    async def not_kept(gmail, shown):
        return False

    monkeypatch.setattr(g, "keep_unread", not_kept)
    assert mail.read_email(sender="Camille").splitlines()[0].endswith("(non lu, maintenant marqué lu)")
    row.unread, kept[:] = False, []
    monkeypatch.setattr(g, "keep_unread", keep_unread)
    assert mail.read_email(sender="Camille").splitlines()[0].endswith("reçu 20:07") and kept == []


def test_named_recipient_looked_up_in_google_contacts(with_gmail, monkeypatch):
    mail = with_gmail
    sent = {}

    async def look_up(gmail, name):
        return [
            Contact("Gérard Martin", "gerard.martin@gmail.com"),
            Contact("Paul Durand", "paul.durand@example.org"),
        ]

    async def new_message(gmail, to, cc, subject, body, files):
        sent.update(to=to, subject=subject)
        return g.Draft(
            _place(f"Nouveau message - {ACCOUNT} - Gmail", shown=True), page("compose_suggest"), None
        )

    async def send(gmail, place, name):
        sent["sent"] = True
        return ""

    monkeypatch.setattr(g, "find_contacts_page", look_up)
    monkeypatch.setattr(g, "new_message", new_message)
    monkeypatch.setattr(g, "send", send)
    out = asyncio.run(mail.send_email(["gérard martin"], "Musée", "Bonjour"))
    assert sent == {"to": ["gerard.martin@gmail.com"], "subject": "Musée", "sent": True}
    assert out == "Message « Musée » envoyé avec Gmail : Gmail a confirmé « Message envoyé »."
    with pytest.raises(ToolError, match="invalide"):
        asyncio.run(mail.send_email(["gerard point martin@gmail"], "x", "y"))


def test_send_open_email_picks_the_message_being_written(with_gmail, monkeypatch):
    mail = with_gmail
    compose = page("compose_suggest")
    new = _place(f"Nouveau message - {ACCOUNT} - Gmail")
    reply_tab = _place(f"Sortie - {ACCOUNT} - Gmail", shown=True)
    reply = g.Compose(Node((":1.1", "/x")), "Re: Sortie")
    sent = []

    async def drafts(gmail):
        return [(new, g.composes(compose)[0]), (reply_tab, reply)]

    async def send(gmail, place, name):
        sent.append(name)
        return ""

    monkeypatch.setattr(g, "drafts", drafts)
    monkeypatch.setattr(g, "send", send)
    assert asyncio.run(mail.send_open_email()).startswith("Message « Re: Sortie » envoyé avec Gmail")
    assert asyncio.run(mail.send_open_email("capture")).startswith("Message « Capture » envoyé")
    assert sent == ["Re: Sortie", "Capture"]
    assert len(mail.went_home) == 2  # Gmail's tab back to the inbox (a watch reads its lines)
    with pytest.raises(ToolError, match="aucun message en cours nommé « Vacances »"):
        asyncio.run(mail.send_open_email("Vacances"))


def test_gmail_account_of_the_settings_checked(monkeypatch):
    from orapheo.config import DesktopConfig
    from orapheo.mcp_servers import mail

    monkeypatch.setattr(mail, "desktop_settings", lambda: DesktopConfig(gmail=""))
    assert mail._gmail() is None
    monkeypatch.setattr(mail, "desktop_settings", lambda: DesktopConfig(gmail="camille point essai"))
    with pytest.raises(ToolError, match="invalide"):
        mail._gmail()
    monkeypatch.setattr(mail, "desktop_settings", lambda: DesktopConfig(gmail=ACCOUNT))
    assert mail._gmail().account == ACCOUNT


def test_clipboard_given_back_after_pasting_files(monkeypatch):
    from orapheo.desktop import clipboard

    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(("text", text)))
    monkeypatch.setattr(clipboard, "copy_files", lambda paths: copied.append(("files", paths)))
    assert clipboard.restore(clipboard.Content("text", text="avant"))
    assert clipboard.restore(clipboard.Content("files", files=["/tmp/a.pdf"]))
    assert not clipboard.restore(clipboard.Content("image", types=["image/png"]))
    assert not clipboard.restore(clipboard.Content("secret"))
    assert copied == [("text", "avant"), ("files", ["/tmp/a.pdf"])]


# --- attachments, and the tab back to the inbox ----------------------------------------------


def test_attachment_buttons_by_file_name():
    tree = _n(
        "document web", "", "",
        _n("button", "Télécharger la pièce jointe Fiche.odt"),
        _n("button", "Télécharger toutes les pièces jointes"),
        _n("button", "Ajouter la pièce jointe Fiche.odt à Drive"),
        _n("button", "Télécharger la pièce jointe Plan (v2).pdf"),
    )  # fmt: skip
    assert list(g.attachment_buttons(tree)) == ["Fiche.odt", "Plan (v2).pdf"]


def test_file_downloaded_once_the_browser_has_finished(tmp_path):
    import os
    import time

    since = time.time()
    part = tmp_path / "Fiche.odt.part"
    (tmp_path / "Fiche.odt").write_bytes(b"")  # the browser's place holder
    part.write_bytes(b"x")
    assert g.downloaded([tmp_path], "Fiche.odt", since) is None
    part.unlink()
    (tmp_path / "Fiche.odt").write_bytes(b"PK")
    assert g.downloaded([tmp_path], "Fiche.odt", since) == tmp_path / "Fiche.odt"
    old = tmp_path / "Plan.pdf"
    old.write_bytes(b"%PDF")
    os.utime(old, (since - 3600, since - 3600))
    (tmp_path / "Plan(1).pdf").write_bytes(b"%PDF")  # taken: the browser numbers it
    assert g.downloaded([tmp_path], "Plan.pdf", since) == tmp_path / "Plan(1).pdf"
    deep = tmp_path / "Documents" / "Sorties"
    deep.mkdir(parents=True)
    (deep / "Note.txt").write_text("x")
    assert g.downloaded([tmp_path], "Note.txt", since) is None  # not looked for below
    assert g.downloaded([tmp_path], "Note.txt", since, depth=3) == deep / "Note.txt"


def test_window_choosing_where_to_save():
    from orapheo.desktop import wayland

    assert g._save_dialog(wayland.Window("1", "", "com.system76.CosmicFilesDialog"))
    assert g._save_dialog(wayland.Window("2", "Enregistrer", "xdg-desktop-portal-gnome"))
    assert not g._save_dialog(wayland.Window("3", "Gmail", "firefox"))
    assert not g._save_dialog(None)


class _NoBus:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_name_taken_given_a_free_one_in_the_window_choosing_where_to_save(monkeypatch, tmp_path):
    from orapheo.desktop import wayland

    (tmp_path / "Fiche.odt").write_bytes(b"old")  # in the browser's folder: never replaced
    dialog = wayland.Window("9", "Enregistrer", "com.system76.CosmicFilesDialog")
    browser = wayland.Window("1", "Gmail", "org.mozilla.firefox")
    front, typed, pressed = [dialog], [], []

    async def click(a11y, ref):
        return True

    def press_in(window, keys):
        assert window is front[0]
        pressed.append(keys)
        if keys == "Return":  # the browser saves under the name typed, the window closes
            (tmp_path / typed[-1]).write_bytes(b"new")
            front[0] = browser

    monkeypatch.setattr(g, "Accessibility", _NoBus)
    monkeypatch.setattr(g, "click", click)
    monkeypatch.setattr(wayland, "front_window", lambda: front[0])
    monkeypatch.setattr(g, "press_in", press_in)
    monkeypatch.setattr(g, "_name_in", lambda window, name: typed.append(name))
    button = _n("button", "Télécharger la pièce jointe Fiche.odt")
    file = asyncio.run(g.download(button, "Fiche.odt", [tmp_path], []))
    assert typed == ["Fiche (2).odt"] and pressed == ["Return"]
    assert file == tmp_path / "Fiche (2).odt" and file.read_bytes() == b"new"
    assert (tmp_path / "Fiche.odt").read_bytes() == b"old"


def test_folded_messages_unfolded_for_their_attachments(monkeypatch):
    folded = _n("document web", "", "", _n("button", "Tout développer"))
    unfolded = _n("document web", "", "", _n("button", "Télécharger la pièce jointe Fiche.odt"))
    place = _place(f"Sortie - {ACCOUNT} - Gmail", shown=True)
    clicked = []

    async def click(a11y, ref):
        clicked.append(ref)
        return True

    async def wait(a11y, accept, **kw):
        assert not accept(place, folded) and accept(place, unfolded)
        return place, unfolded

    async def full_texts(a11y, node):
        pass

    gmail = g.Gmail(ACCOUNT, open_url=lambda url: None)
    monkeypatch.setattr(g, "Accessibility", _NoBus)
    monkeypatch.setattr(g, "click", click)
    monkeypatch.setattr(g, "full_texts", full_texts)
    monkeypatch.setattr(gmail, "wait", wait)
    shown = asyncio.run(g.expand_all(gmail, g.Shown(place, folded, None)))
    assert shown.tree is unfolded and len(clicked) == 1
    already = g.Shown(place, unfolded, None)
    assert asyncio.run(g.expand_all(gmail, already)) is already and len(clicked) == 1


def test_attachment_saved_from_gmail_into_the_folder_asked(with_gmail, monkeypatch, tmp_path):
    mail = with_gmail
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    downloads, documents = tmp_path / "Téléchargements", tmp_path / "Documents"
    downloads.mkdir()
    documents.mkdir()
    (documents / "Fiche.odt").write_bytes(b"old")  # never replaced
    tree = _n("document web", "", "", _n("button", "Télécharger la pièce jointe Fiche.odt"))
    row = g.Row(True, "Camille", "Sortie", "", None)
    place = _place(f"Sortie - {ACCOUNT} - Gmail", shown=True)
    kept = []

    async def opened(gmail, sender, subject, folder, unread_only, rank):
        return row, g.Shown(place, tree, None)

    async def download(button, name, folders, wider):
        assert folders == [downloads, documents]
        (downloads / name).write_bytes(b"new")
        return downloads / name

    async def keep_unread(gmail, shown):
        kept.append(shown)
        return True

    monkeypatch.setattr(g, "open_conversation", opened)
    monkeypatch.setattr(g, "download", download)
    monkeypatch.setattr(g, "keep_unread", keep_unread)
    out = mail.save_attachment(sender="Camille", destination="~/Documents")
    assert out == "Enregistré :\n- ~/Documents/Fiche (2).odt"
    assert (documents / "Fiche.odt").read_bytes() == b"old"
    assert (documents / "Fiche (2).odt").read_bytes() == b"new"
    assert not (downloads / "Fiche.odt").exists()
    assert len(kept) == 1 and len(mail.went_home) == 1  # left unread, Gmail back to the inbox
    with pytest.raises(ToolError, match="aucune pièce jointe « devis »"):
        mail.save_attachment(sender="Camille", names=["devis"])
    assert len(kept) == 2 and len(mail.went_home) == 2  # opened all the same: put back


# --- Gmail in English (its language is the Google account's, not the assistant's) -------------


def test_dates_of_gmail_in_english():
    assert g.parse_date("Mon, Dec 14, 2026, 8:09 PM") == datetime(2026, 12, 14, 20, 9)
    assert g.parse_date("Mon, Dec 14, 2026, 8:09 AM") == datetime(2026, 12, 14, 8, 9)
    assert g.parse_date("Mon, Dec 14, 2026, 12:05 AM") == datetime(2026, 12, 14, 0, 5)
    assert g.parse_date("Mon, Dec 14, 2026, 12:05 PM") == datetime(2026, 12, 14, 12, 5)
    assert g.parse_date("Mon 14 Dec 2026, 20:09") == datetime(2026, 12, 14, 20, 9)  # English (UK)
    assert g.parse_date("Sep 3, 2026, 9:00 AM") == datetime(2026, 9, 3, 9, 0)
    assert g.parse_date("lun. 14 déc. 2026 20:09") == datetime(2026, 12, 14, 20, 9)


def _node(role: str, name: str = "", children=(), text: str = "") -> Node:
    node = Node((":1.1", f"/{next(_refs)}"), role=role, name=name, states=0, interfaces=[], text=text)
    node.children = list(children)
    return node


def test_side_menu_of_gmail_in_english():
    menu = _node(
        "document web",
        children=[
            _node("link", "Inbox 3 unread"),
            _node("button", "Google Account: Camille Essai (camille.essai@gmail.com)"),
            _node(
                "section",
                "Labels",
                [_node("link", "Inbox", [_node("static", text="Inbox")]), _node("link", "Shopping has menu")],
            ),
        ],
    )
    assert g.unread_count(menu) == 3
    assert g.unread_count(_node("document web", children=[_node("link", "Inbox")])) == 0
    assert g.own_identity(menu) == ("Camille Essai", ACCOUNT)
    assert g.folder_labels(menu) == ["Inbox", "Shopping"]


def test_folders_said_in_english():
    labels = ["Inbox", "Shopping"]
    assert g.find_folder("the inbox", labels) is g.INBOX
    assert g.find_folder("Sent Mail", labels).fragment == "sent"
    assert g.find_folder("my drafts folder", labels).fragment == "drafts"
    assert g.find_folder("junk", labels).fragment == "spam"
    assert g.find_folder("Shopping", labels).search == "label:shopping"
    assert "Inbox (2)".startswith(g.INBOX.titles) and "Sent Mail".startswith(g.SYSTEM_FOLDERS[1][1].titles)


def test_a_message_and_its_buttons_in_english():
    item = _node(
        "list item",
        children=[
            _node("heading", "Gérard Martin gerard.martin@gmail.com"),
            _node("table cell", "8:06 PM (2 hours ago) Not starred", [_node("check box", "Not starred")]),
            _node("button", "Reply"),
            _node("section", children=[_node("static", text="See you tomorrow.")]),
            _node("static", text="One attachment"),
            _node("static", text="• Scanned by Gmail"),
            _node("button", "Download attachment Fiche de sortie.odt"),
        ],
    )
    thread = _node(
        "document web", children=[item, _node("button", "Expand all"), _node("button", "Reply all")]
    )
    (message,) = g.messages(thread)
    assert (message.sender, message.address, message.when) == (
        "Gérard Martin",
        "gerard.martin@gmail.com",
        "8:06 PM",
    )
    assert message.shown and message.text == "See you tomorrow."
    assert g.reply_button(thread, everyone=True).name == "Reply all"
    assert g.reply_button(thread, everyone=False).name == "Reply"
    assert list(g.attachment_buttons(thread)) == ["Fiche de sortie.odt"]
    assert g._expand_button(thread) is not None


def test_a_message_being_written_in_english():
    compose = _node(
        "dialog",
        "New Message",
        [_node("entry", "Message Body"), _node("button", "Send ‪(Ctrl-Enter)‬")],
    )
    page_ = _node("document web", children=[compose])
    (found,) = g.composes(page_)
    assert found.name == "New Message" and g.body_field(found) is not None
    assert g.is_compose_title("New Message")
    assert g._sent_marks(_node("document web", children=[_node("section", "Message sent")])) == 1
    sending = _node("document web", children=[_node("alert", "Sending... Undo")])
    assert g._alerts(sending) == []


def test_empty_lists_and_unread_lines_in_english():
    assert g.is_empty_list(
        _node("document web", children=[_node("table cell", "No conversations with this label")])
    )
    assert g.is_empty_list(
        _node("document web", children=[_node("table cell", "No messages matched your search.")])
    )


# pages captured from Firefox with the test account's Google language set to English (19 December
# 2026): the inbox, an empty label, a search without results, a message being written, and a
# conversation with its attachment and an answer open under it


def test_english_inbox_captured():
    inbox = page("en_inbox")
    found = g.rows(inbox)
    first, second = found[0], found[1]
    assert first.unread and first.senders == "Google" and first.date == datetime(2026, 12, 18, 23, 58)
    assert not second.unread and second.senders == "me, Gérard (2)"
    assert second.subject == "Rendez-vous au musée lundi à 9h"
    assert second.attachments == ["Essai assistant - sortie au musée (corrigé).docx"]
    assert second.date == datetime(2026, 12, 15, 8, 32)  # « Tue, Dec 15, 2026, 8:32 AM »
    assert g.unread_count(inbox) == 1
    assert g.own_identity(inbox) == ("Camille Essai", ACCOUNT)
    assert g.folder_labels(inbox) == ["Inbox", "Starred", "Snoozed", "Sent", "Drafts", "Purchases"]
    assert not g.is_empty_list(inbox)


def test_english_empty_lists_captured():
    assert g.is_empty_list(page("en_label_empty")) and not g.rows(page("en_label_empty"))
    assert g.is_empty_list(page("en_search_empty"))  # « No matches »


def test_english_conversation_captured():
    thread = page("en_thread")
    (message,) = g.messages(thread)
    assert (message.sender, message.address, message.when) == ("Camille Essai", ACCOUNT, "10:02 AM")
    # (followed here by the recipient of the answer open under it)
    assert message.shown and message.text.startswith("Hello,\nthis is an English test of the assistant.")
    assert list(g.attachment_buttons(thread)) == ["essai-en-331.txt"]
    assert g.reply_button(thread, everyone=False).name == "Reply"
    assert any(
        normalized.startswith(g.UNREAD_BUTTON) for normalized in (n.name.lower() for n in g.walk(thread))
    )
    (answer,) = g.composes(thread)  # the answer opened under it
    assert g.body_field(answer) is not None


def test_english_new_message_captured():
    compose = page("en_compose")
    assert g.is_compose_title(g.page_title(compose.name, ACCOUNT))  # « Compose Mail »
    (found,) = g.composes(compose)
    assert g.body_field(found) is not None


# --- on Windows (Chrome, UI Automation; captured in December 2026) ------------------------------


def test_windows_inbox_read_as_on_linux():
    inbox = g.common(page("win_inbox"))
    assert g.unread_count(inbox) == 4
    assert g.own_identity(inbox) == ("Camille Essai", ACCOUNT)
    assert g.folder_labels(inbox) == ["Inbox", "Starred", "Snoozed", "Sent", "Drafts", "Purchases"]
    found = g.rows(inbox)
    assert len(found) == 11 and [r.unread for r in found[:5]] == [True, False, True, True, True]
    assert (found[0].senders, found[0].subject) == ("Google", "Security alert")
    assert found[0].date == datetime(2026, 12, 23, 14, 42)
    joined = found[3]
    assert (joined.senders, joined.subject) == ("me (2)", "Test EN 3.31")
    assert joined.attachments == ["essai-en-331.txt"] and joined.link is not None
    assert found[5].senders == "me, Gérard (2)"
    assert found[5].date is None  # the mouse over it: its buttons in the place of its date
    assert not g.is_empty_list(inbox)


def test_windows_search_results_lose_the_folder_named_before_the_subject():
    search = g.common(page("win_search"))
    assert [r.subject for r in g.rows(search)][:3] == ["Security alert", "test", "Test EN 3.31"]
    line = "unread, Google , Inbox , 2:42 PM , …"
    assert g._listed_subject("Inbox Inbox", line) == "Inbox"  # a subject so named
    assert g._listed_subject("Sans repère", line) == "Sans repère"


def test_windows_empty_label():
    empty = g.common(page("win_label_empty"))
    assert g.rows(empty) == [] and g.is_empty_list(empty)


def test_windows_conversation_text_without_its_header_its_sentences_whole():
    found = g.messages(g.common(page("win_thread")))
    assert [(m.sender, m.when, m.shown) for m in found] == [
        ("Camille Essai", "2:56 PM", True), ("Camille Essai", "2:56 PM", True),
    ]  # fmt: skip
    assert found[0].address == ACCOUNT
    assert found[0].text == "Bonjour,\n\nceci est un essai à 10 €.\nÀ bientôt"
    assert found[1].text == "Réponse d'essai, c'est noté."


def test_windows_blocks_of_a_laid_out_mail_kept_apart():
    pieces = ["Google a remarqué ", "une connexion", " à votre compte.", "Vérifier", "© 2026"]
    item = _n("list item", "", "", *[_n("static", p) for p in pieces])
    assert g._windows_text(item) == "Google a remarqué une connexion à votre compte.\nVérifier\n© 2026"


def test_folder_chosen_in_the_browser_for_its_downloads(monkeypatch, tmp_path):
    from orapheo import browserdirs

    chosen, other = tmp_path / "D", tmp_path / "E"
    chosen.mkdir()
    other.mkdir()
    chrome, firefox = tmp_path / "chrome", tmp_path / "firefox"
    for profile, text in (
        ("Default", json.dumps({"download": {"default_directory": str(chosen)}})),
        ("Profile 1", json.dumps({"download": {"default_directory": str(tmp_path / "gone")}})),
        ("Profile 2", "{ being writ"),
    ):
        (chrome / profile).mkdir(parents=True)
        (chrome / profile / "Preferences").write_text(text, encoding="utf-8")
    (firefox / "abc.default").mkdir(parents=True)
    prefs = firefox / "abc.default" / "prefs.js"
    line = f'user_pref("browser.download.dir", {json.dumps(str(other))});\n'
    prefs.write_text(line + 'user_pref("browser.download.folderList", 2);\n', encoding="utf-8")
    monkeypatch.setattr(browserdirs, "_profiles", lambda: ([chrome, tmp_path / "none"], [firefox]))
    assert browserdirs.download_folders() == [chosen, other]
    prefs.write_text(line + 'user_pref("browser.download.folderList", 1);\n', encoding="utf-8")
    assert browserdirs.download_folders() == [chosen]  # Firefox back to the usual folder


def test_a_page_read_on_linux_is_left_as_it_is():
    node = _n("grouping", "Libellés", "", _n("push button", "Envoyer"))
    assert g.common(node).role == "grouping" and node.children[0].role == "push button"


def test_unread_count_of_a_tab_s_title():
    def count(page_name: str) -> int | None:
        return g.unread_in_title(f"{page_name} - {ACCOUNT} - Gmail", ACCOUNT)

    assert count("Inbox (4)") == 4 and count("Boîte de réception (1 204)") == 1204
    assert count("Boîte de réception") == 0
    assert count("Sortie au musée (2)") is None


def test_browser_window_titles():
    page_name = f"Inbox (4) - {ACCOUNT} - Gmail"
    for title in (
        f"{page_name} — Mozilla Firefox",
        f"{page_name} - Google Chrome",
        f"{page_name} et 2 pages de plus - Personnel – Microsoft\u200b Edge",
    ):
        assert g.window_shows(title, ACCOUNT)
    assert not g.window_shows("Inbox - autre@gmail.com - Gmail - Google Chrome", ACCOUNT)


class _Chrome:
    """A Chrome window on Windows: only the page of the tab shown is published."""

    def __init__(self, titles: list[str], front: int) -> None:
        self.window = AppWindow("chrome", "", ("hwnd", "7"), active=True)
        self.tabs = [
            Node(("uia", f"t{i}"), "page tab", t, 1 << SHOWING, actions=["select"])
            for i, t in enumerate(titles)
        ]
        self.pages = {f"t{i}": t for i, t in enumerate(titles)}
        self.clicked: list[str] = []
        self.show(front)

    def show(self, index: int) -> None:
        for i, tab in enumerate(self.tabs):
            tab.states = 1 << SHOWING | ((1 << SELECTED) if i == index else 0)
        self.front = index

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def windows(self):
        return [self.window]

    async def documents(self, ref):
        title = self.tabs[self.front].name.split(" - Memory usage")[0]
        document = Node(("uia", f"d{self.front}"), "document web", title, 1 << SHOWING)
        return [document], self.tabs

    async def tree(self, ref, max_nodes=5000):
        if ref[1].startswith("t"):
            return Node(ref, "page tab", "", 1 << SHOWING)
        read = page("win_inbox")
        read.ref, read.name = ref, self.tabs[int(ref[1][1:])].name
        return read

    async def element(self, ref):
        tab = next(t for t in self.tabs if t.ref == ref)
        tab.interfaces = [g.ACTION]
        return tab

    async def do_action(self, ref, index):
        self.clicked.append(ref[1])
        self.show(int(ref[1][1:]))
        return True


def test_gmail_in_a_tab_behind_is_known_then_shown(monkeypatch):
    inbox = f"Inbox (4) - {ACCOUNT} - Gmail - Memory usage - 312 MB"
    chrome = _Chrome(["Reptiles - Wikipedia", inbox], front=0)
    monkeypatch.setattr(g, "POLL_S", 0)
    monkeypatch.setattr(g, "Accessibility", lambda: chrome)
    opened = []
    gmail = g.Gmail(ACCOUNT, open_url=opened.append)

    behind = asyncio.run(gmail.place(chrome))
    assert behind.behind and not behind.shown and behind.title == f"Inbox (4) - {ACCOUNT} - Gmail"
    unread, listed, _ = asyncio.run(g.watch_rows(gmail))  # a watch: its title read, nothing touched
    assert (unread, listed, chrome.clicked) == (4, None, [])

    shown = asyncio.run(gmail.opened(chrome))  # a request: the tab shown, no second one opened
    assert not shown.behind and shown.shown and chrome.clicked == ["t1"] and opened == []
    assert asyncio.run(g.watch_rows(gmail))[1]  # its lines, now that it is shown


def test_a_message_sent_is_not_confused_with_its_tab_put_behind():
    place = _place(f"Compose Mail - {ACCOUNT} - Gmail", shown=True)
    behind = g.Place(place.window, place.tab, place.tab, behind=True)
    assert g._same(place, place) and g._same(behind, place)
    assert not g._same(_place(f"Inbox - {ACCOUNT} - Gmail"), place)


def test_files_in_the_windows_clipboard():
    import struct

    pytest.importorskip("ctypes.wintypes")
    from orapheo.platform.windows.clipboard import drop_files

    data = drop_files(["C:\\Été.odt", "C:\\b.txt"])
    start, x, y, frame, wide = struct.unpack("<IiiII", data[:20])
    assert (start, x, y, frame, wide) == (20, 0, 0, 0, 1)
    assert data[start:].decode("utf-16-le") == "C:\\Été.odt\0C:\\b.txt\0\0"
