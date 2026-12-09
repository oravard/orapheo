"""Mail received, read from Thunderbird's folder indexes (Mork): mork.py, mailstore.py and the
list_emails tool. The index below copies the shapes met in a real one."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aivoicecontrol import mailstore
from aivoicecontrol.mcp_servers import mail
from aivoicecontrol.mork import Mork


def hexdate(text: str) -> str:
    return format(int(datetime.fromisoformat(text).timestamp()), "x")


INDEX = f"""// <!-- <mdb:mork:z v="1.4"/> -->
< <(a=c)> // (f=iso-8859-1)
  (80=ns:msg:db:row:scope:msgs:all)(81=subject)(82=sender)(86=date)(88=flags)
  (96=ns:msg:db:table:kind:msgs)(9F=ns:msg:db:row:scope:dbfolderinfo:all)
  (A0=ns:msg:db:table:kind:dbfolderinfo)(A1=numMsgs)(A2=numNewMsgs)>

<(90=Paul Martin <paul@exemple.fr>)(91=R$C3$A9union de lundi)(92={hexdate("2026-12-08 09:15")})
  (93==?UTF-8?B?w4lsb8Ovc2U=?= <eloise@exemple.fr>)(94=Devoirs \\) rendus)
  (95={hexdate("2026-12-09 08:42")})(96=caf$C3$A9@exemple.fr)(97=Long \\
    sujet)>
{{1:^80 {{(k^96:c)(s=9)}}
  [1(^82^90)(^81^91)(^86^92)(^88=1)]
  [2(^82^93)(^81^94)(^86^95)(^88=10)]
  [3(^82^96)(^81^97)(^86={hexdate("2026-12-07 18:00")})(^88=0)]}}
[1:^9F(^A1=3)(^A2=1)]

@$${{5E{{@
<(98={hexdate("2026-12-09 10:05")})>
{{1:^80 {{(k^96:c)(s=9)}}
  [4(^82=Jeanne <j@exemple.fr>)(^81=Nouveau)(^86^98)(^88=0)]}}
@$$}}5E}}@

@$${{5F{{@
{{1:^80 {{(k^96:c)(s=9)}} -
  [-3]}}
[-2:^80(^82^93)(^81^94)(^86^95)(^88=11)]
@$$}}5F}}@

@$${{60{{@
[-1:^80(^88=0)]
@$$}}~~}}@

@$${{61{{@
{{1:^80 {{(k^96:c)(s=9)}}
  [5(^81=moitié écrit)]
"""


def test_mork_reads_rows_updates_and_removals():
    index = Mork(INDEX)
    rows = index.table_rows("ns:msg:db:table:kind:msgs")
    assert [r["subject"] for r in rows] == ["Réunion de lundi", "Devoirs ) rendus", "Nouveau"]
    assert rows[1]["flags"] == "11"  # updated in a later transaction (whole row replaced)
    assert rows[0]["flags"] == "1"  # the aborted transaction did not count
    assert index.atoms["97"] == "Long sujet"  # value continued on the next line
    info = index.rows[("ns:msg:db:row:scope:dbfolderinfo:all", "1")]
    assert info == {"numMsgs": "3", "numNewMsgs": "1"}


def profile_with(tmp_path: Path) -> Path:
    account = tmp_path / "profile" / "ImapMail" / "imap.exemple.fr"
    (account / "Travail.sbd").mkdir(parents=True)
    (account / "INBOX.msf").write_text(INDEX, encoding="latin-1")
    (account / "Travail.msf").write_text("", encoding="latin-1")
    (account / "Travail.sbd" / "Projets.msf").write_text("", encoding="latin-1")
    return tmp_path / "profile"


def test_folders_and_messages(tmp_path):
    available = mailstore.folders(profile_with(tmp_path))
    assert [f.name for f in available] == ["INBOX", "Travail", "Travail/Projets"]
    assert [f.name for f in mailstore.find_folders(available, "boîte de réception")] == ["INBOX"]
    assert [f.name for f in mailstore.find_folders(available, "projets")] == ["Travail/Projets"]
    assert mailstore.find_folders(available, "vacances") == []
    messages = mailstore.read_messages(available[0])
    assert [(m.sender, m.subject, m.unread) for m in messages] == [
        ("Jeanne", "Nouveau", True),
        ("Éloïse", "Re: Devoirs ) rendus", False),  # read (flag 1), « Re: » kept apart (flag 0x10)
        ("Paul Martin", "Réunion de lundi", False),
    ]


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    profile = profile_with(tmp_path)
    monkeypatch.setattr(mail, "thunderbird_profile", lambda: profile)
    monkeypatch.setattr(mailstore, "thunderbird_running", lambda: True)


def test_list_emails(mailbox, monkeypatch):
    assert mail.list_emails(count=2) == (
        "Messages les plus récents (boîte de réception) :\n"
        "- 9/12 10:05 · Jeanne · Nouveau (non lu)\n"
        "- 9/12 08:42 · Éloïse · Re: Devoirs ) rendus"
    )
    unread = mail.list_emails(unread_only=True)
    assert unread.splitlines() == [
        "Messages non lus les plus récents (boîte de réception) :",
        "- 9/12 10:05 · Jeanne · Nouveau",  # no mark: reading a message must not look like a new one
    ]
    assert mail.list_emails(folder="Travail") == "Aucun message reçu (Travail)."
    with pytest.raises(ToolError, match="Dossiers : boîte de réception, Travail, Travail/Projets"):
        mail.list_emails(folder="vacances")
    monkeypatch.setattr(mailstore, "thunderbird_running", lambda: False)
    assert (
        mail.list_emails(unread_only=True)
        .splitlines()[-1]
        .startswith("Remarque : Thunderbird est fermé, liste telle qu'il l'a laissée (le ")
    )


def test_no_thunderbird(monkeypatch):
    monkeypatch.setattr(mail, "thunderbird_profile", lambda: None)
    with pytest.raises(ToolError, match="Thunderbird"):
        mail.list_emails()
