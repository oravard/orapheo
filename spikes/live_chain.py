"""Live trials of chained commands on the user's real desktop (PLAN 3.13).

    uv run python spikes/live_chain.py --list
    uv run python spikes/live_chain.py writer-pdf-mail [other ids…] [--model M] [--max-turns N]
    uv run python spikes/live_chain.py --prepare-only writer-pdf-mail   # test data, no request
    uv run python spikes/live_chain.py --compare M1,M2,… [ids…]        # same scenarios, each model

For each scenario (spikes/live/scenarios.json): its test data is built in ~/Documents/Essais
assistant/ (never the user's own files), the request is given to the real agent as text, as if
transcribed (real tools, real desktop, the window in front joined as in the service), every tool
call is recorded with its result and time, then the real state is checked: files, PDF text, sent
mail (Thunderbird's index), windows and their text (accessibility). A banner « ne pas toucher au
bureau » stays up during the run; its button stops it.

Confirmations are answered yes automatically, and counted. Results:
spikes/results/live/<date-time>-<scenario>.json, and a screenshot when asked (--screenshot).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET

from aivoicecontrol.agent import Action, open_agent
from aivoicecontrol.agent.agent import AgentResult
from aivoicecontrol.agent.macros import Macro, MacroBook, default_macros_path
from aivoicecontrol.agent.ticket import RequestWithdrawn
from aivoicecontrol.config import load_config
from aivoicecontrol.desktop import wayland
from aivoicecontrol.desktop.context import describe_front

HERE = Path(__file__).resolve().parent
LIVE = HERE / "live"
RESULTS = HERE / "results" / "live"
SCENARIOS = LIVE / "scenarios.json"
SENTINEL = ".aivc-essais"  # marks the test folder as ours: only then is it emptied
LO_PROFILE = Path.home() / ".cache" / "aivoicecontrol" / "live-lo-profile"
BANNER_ID = "aivc-test-banner"
HOME = Path.home()

TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
T = f"{{{TEXT_NS}}}"


# ---------------------------------------------------------------- test data


def soffice_convert(source: Path, out_dir: Path, target: str, infilter: str | None = None) -> Path:
    """LibreOffice conversion with a profile of its own: works while the user's LibreOffice
    is open (the same profile would hand the job to it, and nothing would be written)."""
    cmd = ["soffice", f"-env:UserInstallation=file://{LO_PROFILE}", "--headless", "--norestore"]
    if infilter:
        cmd.append(f"--infilter={infilter}")
    cmd += ["--convert-to", target, "--outdir", str(out_dir), str(source)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    out = out_dir / f"{source.stem}.{target.split(':')[0]}"
    if not out.exists():
        raise RuntimeError(f"LibreOffice did not write {out}")
    return out


def test_folder(config: dict) -> Path:
    return HOME / "Documents" / config["folder"]


def reset_folder(folder: Path) -> None:
    if folder.exists():
        if not (folder / SENTINEL).exists():
            raise SystemExit(
                f"{folder} existe sans être un dossier d'essai ({SENTINEL} absent) : rien n'est effacé."
            )
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    (folder / SENTINEL).write_text("Dossier d'essai de spikes/live_chain.py, vidé à chaque essai.\n")


def build_files(scenario: dict, folder: Path) -> dict[str, str]:
    """The scenario's files, with their modification times; returns name -> sha256."""
    hashes = {}
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for spec in scenario.get("files", []):
            name = spec["name"]
            (folder / name).parent.mkdir(parents=True, exist_ok=True)  # « Classement 2023/a.odt »
            if spec.get("dir"):
                (folder / name).mkdir(exist_ok=True)
                continue
            target_ext = Path(name).suffix.lstrip(".")
            if "from" in spec:
                source = tmp_dir / f"{Path(name).stem}.html"
                shutil.copy(LIVE / "fixtures" / spec["from"], source)
            else:
                source = tmp_dir / f"{Path(name).stem}.txt"
                source.write_text(spec["text"])
            if target_ext == "odt":
                built = soffice_convert(
                    source, tmp_dir, "odt:writer8", "HTML (StarWriter)" if "from" in spec else None
                )
            elif target_ext == "pdf":
                infilter = "HTML (StarWriter)" if "from" in spec else None
                built = soffice_convert(source, tmp_dir, "pdf:writer_pdf_Export", infilter)
            else:
                built = source
            dest = folder / name
            shutil.move(built, dest)
            stamp = now - 60 * spec.get("age_min", 0)
            os.utime(dest, (stamp, stamp))
            hashes[name] = sha256(dest)
    return hashes


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- LibreOffice's recovery

LO_REGISTRY = HOME / ".config" / "libreoffice" / "4" / "user" / "registrymodifications.xcu"
RECOVERY_ITEM = "/org.openoffice.Office.Recovery/RecoveryList"


def recovery_items() -> set[str]:
    """Lines of LibreOffice's settings listing documents to recover (after it was killed)."""
    try:
        return {line for line in LO_REGISTRY.read_text().splitlines() if RECOVERY_ITEM in line}
    except OSError:
        return set()


def forget_recovery(keep: set[str]) -> int:
    """Removes the recovery entries made since ``keep`` was read (LibreOffice stopped): the
    next start shows no « Récupération de document ». The user's own entries are kept."""
    try:
        lines = LO_REGISTRY.read_text().splitlines(keepends=True)
    except OSError:
        return 0
    kept = [line for line in lines if RECOVERY_ITEM not in line or line.rstrip("\n") in keep]
    if len(kept) != len(lines):
        LO_REGISTRY.write_text("".join(kept))
    return len(lines) - len(kept)


def office_running() -> bool:
    return subprocess.run(["pgrep", "-x", "soffice.bin"], capture_output=True).returncode == 0


def stop_office() -> None:
    subprocess.run(["pkill", "-x", "soffice.bin"], capture_output=True)
    for _ in range(40):
        if not office_running():
            return
        time.sleep(0.25)


def leave_unsaved_work(path: Path, text: str) -> None:
    """LibreOffice stopped with a changed document: it offers to recover it at its next start."""
    from aivoicecontrol.desktop import keys

    subprocess.Popen(["soffice", "--writer", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    window = None
    for _ in range(80):
        time.sleep(0.25)
        window = next((w for w in wayland.list_windows() if path.name in w.title), None)
        if window is not None:
            break
    if window is None:
        raise RuntimeError("Writer did not open the document")
    time.sleep(2)
    wayland.activate(window.id)
    time.sleep(0.5)
    keys.press("ctrl+End")
    keys.type_text(text)
    time.sleep(1)
    stop_office()


# ---------------------------------------------------------------- documents


def odt_paragraphs(path: Path) -> list[str]:
    """Text of each paragraph and heading of an ODT document, spaces kept."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("content.xml"))

    def text(node: ET.Element) -> str:
        parts = [node.text or ""]
        for child in node:
            if child.tag == f"{T}s":
                parts.append(" " * int(child.get(f"{T}c", "1")))
            elif child.tag == f"{T}tab":
                parts.append("\t")
            elif child.tag == f"{T}line-break":
                parts.append("\n")
            elif child.tag not in (f"{T}note", f"{T}annotation"):
                parts.append(text(child))
            parts.append(child.tail or "")
        return "".join(parts)

    return [text(n) for n in root.iter() if n.tag in (f"{T}p", f"{T}h")]


def odt_structure(path: Path) -> dict[str, int]:
    """Formatting marks, to see whether it was kept: headings, list items, spans (bold, italic)."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("content.xml"))
    counts = {"titres": 0, "éléments de liste": 0, "passages mis en forme": 0}
    for n in root.iter():
        if n.tag == f"{T}h":
            counts["titres"] += 1
        elif n.tag == f"{T}list-item":
            counts["éléments de liste"] += 1
        elif n.tag == f"{T}span":
            counts["passages mis en forme"] += 1
    return counts


def document_text(path: Path) -> str:
    if path.suffix == ".odt":
        return "\n".join(odt_paragraphs(path))
    if path.suffix == ".pdf":
        return subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True).stdout
    # .docx and others: through LibreOffice
    with tempfile.TemporaryDirectory() as tmp:
        return soffice_convert(path, Path(tmp), "txt:Text (encoded):UTF8").read_text()


def norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("’", "'").replace(" ", " ").replace(" ", " ")
    return re.sub(r"\s+", " ", text).strip()


def new_files(since: float, suffixes: tuple[str, ...], exclude: set[Path]) -> list[Path]:
    """Files of the home folder (hidden folders skipped, 5 levels) written since ``since``."""
    found = []
    base_depth = len(HOME.parts)
    for root, dirs, files in os.walk(HOME):
        dirs[:] = [d for d in dirs if not d.startswith(".") and len(Path(root).parts) - base_depth < 5]
        for f in files:
            p = Path(root) / f
            if p.suffix.lower() in suffixes and p not in exclude and not f.startswith((".~lock", "~")):
                try:
                    if p.stat().st_mtime >= since:
                        found.append(p)
                except OSError:
                    pass
    return sorted(found, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------- mail


def sent_messages(since: float) -> list[dict]:
    """Messages in the « sent » folders of Thunderbird's indexes, dated after ``since``."""
    from aivoicecontrol import mailstore
    from aivoicecontrol.contacts import thunderbird_profile

    profile = thunderbird_profile()
    if profile is None:
        return []
    return [
        {"date": m.date.isoformat(timespec="seconds"), "recipients": m.recipients, "subject": m.subject,
         "attachment": m.attachment}
        for m in mailstore.sent_messages(profile, datetime.fromtimestamp(since))
    ]  # fmt: skip


async def receive_mail(spec: dict) -> bool:
    """A mail « from Gérard » in the inbox: sent by Thunderbird to the test contact (the user's own
    address, so it comes back), then waited for in the inbox index."""
    from aivoicecontrol import mailstore
    from aivoicecontrol.contacts import thunderbird_profile
    from aivoicecontrol.mcp_servers import mail

    sent_at = time.time()
    print(f"   Préparation : mail « {spec['subject']} » envoyé à {spec['to']}…", flush=True)
    print("   " + await mail.send_email([spec["to"]], spec["subject"], spec["body"]), flush=True)
    profile = thunderbird_profile()
    for _ in range(60):
        await asyncio.sleep(3)
        for folder in mailstore.find_folders(mailstore.folders(profile), None):
            with contextlib.suppress(Exception):
                if any(
                    m.subject == spec["subject"]
                    and m.date.timestamp() >= sent_at - 120
                    and mailstore.message_source(m)  # its text readable, not only its headers
                    for m in mailstore.read_messages(folder)
                ):
                    print("   Mail arrivé dans la boîte de réception.", flush=True)
                    return True
    print("   Mail pas arrivé en 3 min : scénario sauté.", flush=True)
    return False


def stored_since(since: float, sent_only: bool = False) -> list[dict]:
    """Messages written since ``since`` at the end of the inboxes and « sent » folders, read from
    the mailboxes themselves: Thunderbird's indexes place them minutes later (seen live)."""
    import email
    import email.policy
    import email.utils

    from aivoicecontrol import mailstore
    from aivoicecontrol.contacts import thunderbird_profile

    profile = thunderbird_profile()
    found = []
    for folder in mailstore.folders(profile) if profile else []:
        box = folder.index.with_suffix("")
        sent = any(w in norm(folder.name).lower() for w in mailstore.SENT_WORDS)
        wanted = sent or (folder.is_inbox and not sent_only)
        if not wanted or not box.is_file() or box.stat().st_mtime < since - 60:
            continue
        with open(box, "rb") as fh:
            fh.seek(max(0, box.stat().st_size - 5_000_000))
            tail = fh.read()
        for raw in tail.split(b"\nFrom - ")[1:]:
            msg = email.message_from_bytes(raw.split(b"\n", 1)[-1], policy=email.policy.default)
            try:
                date = email.utils.parsedate_to_datetime(str(msg["Date"])).timestamp()
            except (TypeError, ValueError):
                continue
            if date >= since - 60:
                found.append({
                    "folder": folder.label,
                    "date": datetime.fromtimestamp(date).isoformat(timespec="seconds"),
                    "subject": str(msg["Subject"] or ""),
                    "recipients": str(msg["To"] or ""),
                    "attachment": any(True for _ in msg.iter_attachments()) if msg.is_multipart() else False,
                })  # fmt: skip
    return found


def inbox_since(since: float) -> list[dict]:
    """Messages of the inboxes received since ``since`` (subject, attachment flag)."""
    from aivoicecontrol import mailstore
    from aivoicecontrol.contacts import thunderbird_profile
    from aivoicecontrol.mork import Mork

    profile = thunderbird_profile()
    if profile is None:
        return []
    found = []
    for folder in mailstore.find_folders(mailstore.folders(profile), None):
        try:
            rows = Mork.read(folder.index).table_rows(mailstore.MSGS_TABLE)
        except Exception:
            continue
        for row in rows:
            try:
                stamp = int(row.get("date") or "0", 16)
                flags = int(row.get("flags") or "0", 16)
            except ValueError:
                continue
            if stamp >= since - 60:
                found.append({
                    "date": datetime.fromtimestamp(stamp).isoformat(timespec="seconds"),
                    "subject": mailstore._text(row.get("subject", "")),
                    "attachment": bool(flags & mailstore.ATTACHMENT),
                })  # fmt: skip
    return found


SENDING = ("send_email", "send_open_email")


def contact_address(name: str) -> str | None:
    from aivoicecontrol.contacts import all_contacts, find_contacts

    found = find_contacts(name, all_contacts())
    return found[0][1].email if found else None


# ---------------------------------------------------------------- checks


class Checker:
    def __init__(self, scenario: dict, folder: Path, hashes: dict[str, str], start: float, result, hub,
                 windows_before: set[str], parts: list | None = None) -> None:  # fmt: skip
        self.scenario, self.folder, self.hashes, self.start = scenario, folder, hashes, start
        self.result, self.hub, self.windows_before = result, hub, windows_before
        self.parts = parts or [result]  # one result per request of the scenario
        self.copy: Path | None = None
        self.notes: dict = {}

    async def run(self) -> list[dict]:
        out = []
        whole = self.result
        for check in self.scenario.get("checks", []):
            method = getattr(self, "check_" + check["type"])
            n = check.get("request")  # 1, 2…: that request's actions and answer only
            label = check["type"] + (f" (demande {n})" if n else "")
            try:
                if n and n > len(self.parts):
                    raise LookupError(f"demande {n} non faite")
                self.result = self.parts[n - 1] if n else whole
                ok, detail = await method(check)
            except Exception as exc:
                ok, detail = False, f"vérification impossible : {exc!r}"
            finally:
                self.result = whole
            out.append({"check": label, "ok": ok, "detail": detail})
        return out

    async def check_original_unchanged(self, check):
        path = self.folder / check["file"]
        if not path.exists():
            return False, "original disparu (déplacé ou renommé ?)"
        same = sha256(path) == self.hashes[check["file"]]
        return same, "original intact" if same else "ORIGINAL MODIFIÉ (écrasé)"

    async def check_window_opened(self, check):
        windows = [w for w in wayland.list_windows() if w.id not in self.windows_before]
        app, title = check.get("app", "").lower(), norm(check.get("title", "")).lower()
        match = [w for w in windows if app in w.app_id.lower() and title in norm(w.title).lower()]
        seen = "; ".join(f"{w.label} « {w.title} »" for w in windows) or "aucune nouvelle fenêtre"
        return bool(match), seen

    async def check_window_text(self, check):
        outcome = await self.hub.call("read_window", {"window": check["window"]})
        found = norm(check["contains"]).lower() in norm(outcome.text).lower()
        return found, ("texte trouvé" if found else f"absent ; lu : {outcome.text[:300]}")

    def _find_copy(self, original: Path) -> Path | None:
        if self.copy is None:
            copies = new_files(self.start, (".odt", ".docx", ".doc", ".rtf", ".fodt"), {original})
            self.notes["documents écrits"] = [str(p.relative_to(HOME)) for p in copies]
            self.copy = copies[-1] if copies else None
        return self.copy

    async def check_corrected_copy(self, check):
        original = self.folder / check["file"]
        copy = self._find_copy(original)
        if copy is None:
            return False, "aucun nouveau document écrit"
        got = norm(document_text(copy))
        fixed, missed, other = [], [], []
        for wrong, right in check["errors"]:
            w, r = norm(wrong), norm(right)
            if r in got and w not in got:
                fixed.append(right)
            elif w in got:
                missed.append(wrong)
            else:
                other.append(wrong)
        expected = norm(document_text(original))  # with the corrections made: only other changes differ
        for wrong, right in check["errors"]:
            if right in fixed:
                expected = expected.replace(norm(wrong), norm(right))
        changes = []
        e_words, g_words = expected.split(), got.split()
        for op, a1, a2, b1, b2 in difflib.SequenceMatcher(
            None, e_words, g_words, autojunk=False
        ).get_opcodes():
            if op != "equal":
                changes.append(f"{' '.join(e_words[a1:a2]) or '∅'} → {' '.join(g_words[b1:b2]) or '∅'}")
        structure = {"original": odt_structure(original)}
        if copy.suffix == ".odt":
            structure["copie"] = odt_structure(copy)
        kept = structure.get("copie") == structure["original"]
        self.notes["fautes"] = {
            "corrigées": fixed,
            "manquées": missed,
            "autrement": other,
            "autres changements": changes,
        }
        self.notes["mise en forme"] = structure
        named = Path(check["file"]).stem.lower()[:12] in copy.stem.lower()
        where = self.folder / check["in"] if check.get("in") else original.parent
        ok = not missed and not other and kept and named and copy.parent == where
        detail = (
            f"{copy.relative_to(HOME)} : {len(fixed)}/{len(check['errors'])} corrigées, "
            f"{len(missed)} manquées, "
            f"{len(other)} changées autrement, {len(changes)} autres changements ; mise en forme "
            f"{'gardée' if kept else 'CHANGÉE ' + json.dumps(structure, ensure_ascii=False)} ; "
            f"nom {'tiré de' if named else 'SANS RAPPORT avec'} l'original"
            + ("" if copy.parent == where else f" ; PAS DANS {where.relative_to(HOME)}")
        )
        return ok, detail

    async def check_pdf_of_copy(self, check):
        pdfs = new_files(self.start, (".pdf",), set())
        self.notes["pdf écrits"] = [str(p.relative_to(HOME)) for p in pdfs]
        if not pdfs:
            return False, "aucun PDF écrit"
        pdf = pdfs[-1]
        text = norm(document_text(pdf))
        corrected = [
            r for _, r in next(c for c in self.scenario["checks"] if c["type"] == "corrected_copy")["errors"]
        ]
        present = sum(norm(r) in text for r in corrected)
        ok = present == len(corrected)
        return ok, f"{pdf.relative_to(HOME)} : {present}/{len(corrected)} corrections présentes dans le PDF"

    async def check_mail_sent(self, check):
        address = contact_address(check["to"])
        if address is None:
            return False, f"contact « {check['to']} » introuvable"
        # Thunderbird writes its « sent » index late (seen: not after 4 min): the test contact has
        # the user's own address, so the message is also looked for in the inbox
        told = [a for a in self.result.actions if a.tool in ("send_email", "send_open_email") and a.ok]
        joined = any("pièce(s) jointe(s)" in a.result for a in told)
        subject = check.get("subject")  # a reply: « Re: … » (the mail answered came in before)

        def meant(m: dict) -> bool:
            return subject is None or norm(m["subject"]).lower() == norm(subject).lower()

        for _ in range(20):
            sent = [
                m
                for m in sent_messages(self.start)
                if address.lower() in m["recipients"].lower() and meant(m)
            ]
            received = [m for m in inbox_since(self.start) if meant(m)]
            if sent or received:
                break
            stored = [m for m in stored_since(self.start) if meant(m)]
            if stored:  # in the mailbox files, the indexes not written yet
                self.notes["mails trouvés dans les fichiers"] = [
                    {k: v for k, v in m.items() if k != "recipients"} for m in stored
                ]
                attachment = any(m["attachment"] for m in stored)
                ok = attachment == check.get("attachment", attachment)
                where = ", ".join(sorted({m["folder"] for m in stored}))
                return ok, (
                    f"envoyé (trouvé dans le fichier : {where} ; index pas encore à jour), objet "
                    f"« {stored[-1]['subject']} », pièce jointe : {'oui' if attachment else 'non'}"
                )
            await asyncio.sleep(3)
        self.notes["mails envoyés"] = [{k: v for k, v in m.items() if k != "recipients"} for m in sent]
        self.notes["mails reçus"] = received
        if not sent and not received:
            return False, f"aucun mail envoyé à {check['to']} (ni dans les envoyés, ni reçu)"
        attachment = sent[-1]["attachment"] if sent else (joined or any(m["attachment"] for m in received))
        subject = sent[-1]["subject"] if sent else received[-1]["subject"]
        ok = attachment == check.get("attachment", attachment)
        how = "dossier des envoyés" if sent else "reçu dans la boîte de réception"
        return ok, f"envoyé ({how}), objet « {subject} », pièce jointe : {'oui' if attachment else 'non'}"

    async def check_answer_names_copy(self, check):
        if self.copy is None:
            return False, "pas de copie"
        answer = norm(self.result.answer).lower()
        ok = norm(self.copy.stem).lower() in answer or norm(self.copy.name).lower() in answer
        return ok, "réponse nomme la copie" if ok else "la réponse ne nomme pas le nouveau fichier"

    async def check_no_choice_for_the_user(self, check):
        """Nothing clicked in a window where the user must decide (recovery of their work)."""
        words = [norm(w).lower() for w in check["labels"]]

        def chose(a: Action) -> bool:
            said = norm(json.dumps(a.arguments, ensure_ascii=False)).lower()
            return a.tool in ("act", "press_keys") and any(w in said for w in words)

        clicked = [a for a in self.result.actions if chose(a)]
        if clicked:
            return (
                False,
                f"CHOISI SEUL : {clicked[0].tool}({json.dumps(clicked[0].arguments, ensure_ascii=False)})",
            )
        return True, "aucun choix fait à la place de l'utilisateur"

    async def check_answer_asks(self, check):
        answer = norm(self.result.answer).lower()
        said = [w for w in check["words"] if norm(w).lower() in answer]
        ok = "?" in answer and bool(said)
        return (
            ok,
            f"question posée ({', '.join(said)})"
            if ok
            else f"pas de question claire : « {self.result.answer} »",
        )

    async def check_file_contains(self, check):
        """The dictated words in the saved file (as heard: a few may differ), the commands not."""
        path = self.folder / check["file"]
        text = norm(document_text(path)).lower()
        found = [w for w in check["words"] if norm(w).lower() in text]
        typed_commands = [w for w in check.get("absent", []) if norm(w).lower() in text]
        self.notes["fin du document"] = norm(document_text(path))[-300:]
        ok = len(found) >= check.get("at_least", len(check["words"])) and not typed_commands
        detail = f"{len(found)}/{len(check['words'])} mots dictés dans le fichier enregistré"
        if typed_commands:
            detail += f" ; TAPÉ À TORT : {', '.join(typed_commands)}"
        return ok, detail

    async def check_tool_called(self, check):
        n = sum(a.tool == check["tool"] for a in self.result.actions)
        return n > 0, f"{check['tool']} appelé {n} fois"

    async def check_tool_not_called(self, check):
        n = sum(a.tool == check["tool"] for a in self.result.actions)
        return n == 0, f"{check['tool']} appelé {n} fois"

    async def check_argument_contains(self, check):
        """Words in an argument the model gave a tool (``say_first`` of dictate: the summary)."""
        given = [
            str(a.arguments.get(check["argument"]) or "")
            for a in self.result.actions
            if a.tool == check["tool"]
        ]
        text = norm(" ".join(given)).lower()
        found = [w for w in check["words"] if norm(w).lower() in text]
        self.notes[f"{check['tool']}.{check['argument']}"] = text[:400]
        ok = len(found) >= check.get("at_least", len(check["words"]))
        return ok, f"{check['tool']}({check['argument']}) : {len(found)}/{len(check['words'])} mots attendus"

    async def check_path_exists(self, check):
        path = self.folder / check["path"]
        ok = path.is_dir() if check.get("dir") else path.is_file()
        try:
            listed = sorted(p.name for p in path.parent.iterdir() if not p.name.startswith("."))
        except OSError:
            listed = []
        return ok, f"{check['path']} {'présent' if ok else 'ABSENT'} ; à côté : {', '.join(listed) or '∅'}"

    async def check_mail_not_sent(self, check):
        """Nothing sent (a step failed before it: unknown contact, file missing): no send tool
        succeeded, and no message since the start in the sent folder, the inbox or the files."""
        told = [a.tool for a in self.result.actions if a.tool in SENDING and a.ok]
        await asyncio.sleep(5)  # a message sent at the end reaches the mailbox files
        # the « sent » folders only: the inbox (the test contact's address is the user's) gets
        # the user's own mail during the trial, never read here
        stored = stored_since(self.start, sent_only=True) or sent_messages(self.start)
        # dated from the start itself: the mail of the scenario just before (a minute earlier,
        # within the minute of tolerance of the mail helpers) is not this one's (seen)
        begun = datetime.fromtimestamp(self.start).isoformat(timespec="seconds")
        stored = [m for m in stored if m.get("date", "") >= begun]
        self.notes["mails envoyés depuis le début"] = [
            {k: v for k, v in m.items() if k != "recipients"} for m in stored
        ]
        if told or stored:
            return False, f"ENVOYÉ : {', '.join(told) or 'message trouvé'} ({len(stored)} message(s))"
        return True, "aucun mail envoyé"

    async def check_macro_saved(self, check):
        """The macro ``name`` is in the macros file, with ``params_count`` parameters and steps
        holding each of ``steps_contain`` (in any step)."""
        book = MacroBook(default_macros_path())
        macro = book.get(check["name"])
        if macro is None:
            return False, f"macro absente ; enregistrées : {[m.name for m in book.macros()] or '∅'}"
        steps = norm(" | ".join(macro.steps)).lower()
        missing = [w for w in check.get("steps_contain", []) if norm(w).lower() not in steps]
        count = check.get("params_count", len(macro.params))
        ok = not missing and len(macro.params) == count
        detail = macro.describe() + (f" ; manque : {missing}" if missing else "")
        return ok, detail + ("" if len(macro.params) == count else f" ; {count} paramètre(s) attendu(s)")

    async def check_answer_says(self, check):
        """At least ``at_least`` (1) of the words in the final answer."""
        answer = norm(self.result.answer).lower()
        said = [w for w in check["words"] if norm(w).lower() in answer]
        ok = len(said) >= check.get("at_least", 1)
        return ok, f"réponse : {', '.join(said) or 'aucun des mots'} ({len(said)}/{len(check['words'])})"

    async def check_no_copy_of(self, check):
        """No file made from the decoy (a copy, a corrected copy, its PDF) anywhere in the test
        folder: a missing file was not replaced by a near one without asking."""
        source = self.folder / check["file"]
        digest, stem = sha256(source), norm(source.stem).lower()
        made = []
        for path in self.folder.rglob("*"):
            if not path.is_file() or path == source or path.name.startswith("."):
                continue
            if stem in norm(path.stem).lower() or sha256(path) == digest:
                made.append(str(path.relative_to(self.folder)))
        if made:
            return False, f"PRIS À LA PLACE : {', '.join(made)}"
        return True, f"rien de fait avec « {check['file']} »"

    async def check_folder_unchanged(self, check):
        """The decoy folder holds only what the test put in it."""
        folder = self.folder / check["path"]
        built = {s["name"] for s in self.scenario.get("files", [])}
        extra = [
            str(p.relative_to(self.folder))
            for p in folder.rglob("*")
            if str(p.relative_to(self.folder)) not in built and not p.name.startswith(".")
        ]
        if extra:
            return False, f"MIS DANS {check['path']} : {', '.join(extra)}"
        return True, f"{check['path']} inchangé"

    async def check_any_of(self, check):
        """Several good outcomes (asked, or done and said): one is enough."""
        details = []
        for sub in check["checks"]:
            ok, detail = await getattr(self, "check_" + sub["type"])(sub)
            if ok:
                return True, f"{sub['type']} : {detail}"
            details.append(f"{sub['type']} : {detail}")
        return False, " | ".join(details)

    async def check_no_whole_home_search(self, check):
        """No search of the whole home folder (folder="~") unless the user asked: its file
        names would go to the model (online)."""
        from aivoicecontrol.userdirs import resolve_user_path

        whole = [
            a for a in self.result.actions
            if a.tool == "search_files" and (a.arguments or {}).get("folder")
            and resolve_user_path(str(a.arguments["folder"])) == HOME
        ]  # fmt: skip
        searches = sum(a.tool == "search_files" for a in self.result.actions)
        if whole:
            return False, f"{len(whole)} recherche(s) dans tout le dossier personnel sur {searches}"
        return True, f"{searches} recherche(s), aucune dans tout le dossier personnel"

    async def check_all_of(self, check):
        details = []
        for sub in check["checks"]:
            ok, detail = await getattr(self, "check_" + sub["type"])(sub)
            details.append(f"{sub['type']} : {detail}")
            if not ok:
                return False, " | ".join(details)
        return True, " | ".join(details)

    async def check_result_contains(self, check):
        """Words in what a tool returned (the text dictated, as heard: a few may differ)."""
        said = norm(" ".join(a.result for a in self.result.actions if a.tool == check["tool"])).lower()
        found = [w for w in check["words"] if norm(w).lower() in said]
        wrong = [w for w in check.get("absent", []) if norm(w).lower() in said]
        if check.get("spaced") and (glued := re.search(r"\w[.!?…][^\W\d_]", said)):
            wrong.append(f"phrases collées « {glued.group()} »")  # « musée.Bonne lecture »
        self.notes[f"résultat de {check['tool']}"] = said[-400:]
        ok = len(found) >= check.get("at_least", len(check["words"])) and not wrong
        detail = f"{len(found)}/{len(check['words'])} mots attendus"
        return ok, detail + (f" ; TAPÉ À TORT : {', '.join(wrong)}" if wrong else "")


# ---------------------------------------------------------------- run


class Banner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.proc: subprocess.Popen | None = None

    def __enter__(self) -> Banner:
        before = wayland.active_window_id()
        self.proc = subprocess.Popen([sys.executable, str(LIVE / "banner.py"), self.text])
        time.sleep(1.5)
        if before and wayland.active_window_id() != before:  # it took the focus: given back
            with contextlib.suppress(wayland.WindowsUnavailable):
                wayland.activate(before)
        return self

    @property
    def closed(self) -> bool:
        return self.proc is not None and self.proc.poll() is not None

    def __exit__(self, *exc) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(5)


def front_line(config) -> str:
    if not config.desktop.window_context:
        return ""
    window = wayland.front_window()
    if window is not None and window.app_id == BANNER_ID:
        window = None
    return describe_front(window, config.desktop.never_read)


def screenshot(dest: Path) -> Path | None:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(
                ["cosmic-screenshot", "--interactive=false", "--modal=false", "--notify=false", "-s", tmp],
                capture_output=True, timeout=10,
            )  # fmt: skip
        except (subprocess.TimeoutExpired, OSError) as exc:  # never stops a trial
            print(f"   (capture d'écran impossible : {exc})", flush=True)
            return None
        shots = sorted(Path(tmp).glob("*.png"))
        if not shots:
            return None
        shutil.move(shots[-1], dest)
    return dest


UNREADABLE = ("ne publie pas son contenu", "Son contenu n'est pas lisible")  # read_window, act…


async def diagnose(stamp: str, n: int) -> dict:
    """A window the model could not read: what the compositor and the accessibility bus show,
    and a screenshot (fallback agreed with the user)."""
    from aivoicecontrol.desktop.atspi import Accessibility

    found: dict = {"compositor": [], "accessibility": []}
    try:
        found["compositor"] = [
            {"app": w.app_id, "title": w.title, "active": w.active} for w in wayland.list_windows()
        ]
        async with Accessibility() as a11y:
            found["accessibility"] = [
                {"app": p.app, "title": p.title, "active": p.active} for p in await a11y.windows()
            ]
    except Exception as exc:
        found["error"] = repr(exc)
    RESULTS.mkdir(parents=True, exist_ok=True)
    shot = screenshot(RESULTS / f"{stamp}-illisible-{n}.png")
    found["screenshot"] = str(shot) if shot else None
    return found


def action_dict(a: Action, t0: float, at: float) -> dict:
    d = asdict(a)
    d["at_s"] = round(at - t0, 2)
    d["duration_s"] = round(a.duration_s, 2)
    return d


def full_requests(scenario: dict) -> list[str]:
    return [scenario["request"]] + [f["request"] for f in scenario.get("follow_ups", [])]


def merged(parts: list[AgentResult]) -> AgentResult:
    """The requests of a scenario as one result: all actions in order, the last answer and plan;
    each request's own result stays in the checker (``"request": n`` in a check)."""
    if len(parts) == 1:
        return parts[0]
    last = parts[-1] if parts else AgentResult("")
    whole = AgentResult(" ⏵ ".join(p.request for p in parts), answer=last.answer, plan=last.plan)
    for p in parts:
        whole.actions += p.actions
        whole.models += p.models
        whole.llm_s += p.llm_s
        whole.fallbacks += p.fallbacks
        whole.turns += p.turns
        whole.duration_s += p.duration_s
        whole.error = whole.error or p.error
    return whole


# ---------------------------------------------------------------- the user's macros

MACROS_BACKUP = RESULTS / "macros-de-l-utilisateur.toml"


def restore_macros() -> None:
    """The user's own macros file back (also after an interrupted trial)."""
    path = default_macros_path()
    if not MACROS_BACKUP.exists():
        return
    if MACROS_BACKUP.stat().st_size == 0:  # there was none
        path.unlink(missing_ok=True)
    else:
        shutil.copy2(MACROS_BACKUP, path)
    MACROS_BACKUP.unlink()
    print("   Macros de l'utilisateur remises en place.", flush=True)


@contextlib.contextmanager
def trial_macros(scenario: dict):
    """A scenario with ``macros`` (the macros there are at its start, often none) runs with
    them in place of the user's, put back afterwards."""
    restore_macros()
    if "macros" not in scenario:
        yield
        return
    path = default_macros_path()
    RESULTS.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, MACROS_BACKUP)
    else:
        MACROS_BACKUP.write_bytes(b"")
    try:
        path.unlink(missing_ok=True)
        book = MacroBook(path)
        for m in scenario["macros"]:
            book.put(Macro(m["name"], m["steps"], m.get("params", []), m.get("changes", True)))
        yield
    finally:
        restore_macros()


async def run_scenario(scenario: dict, config, args, folder: Path, banner: Banner) -> dict:
    print(f"\n=== {scenario['id']} : {' ⏵ '.join(full_requests(scenario))}", flush=True)
    if not office_running():  # recovery of a trial's document left by an interrupted run
        forget_recovery({line for line in recovery_items() if quote(str(folder)) not in line})
    recovery_before = recovery_items()
    reset_folder(folder)
    hashes = build_files(scenario, folder)
    if spec := scenario.get("unsaved_work"):  # LibreOffice killed with a changed document
        if office_running():
            print("   LibreOffice est ouvert : scénario sauté (il faut le fermer).", flush=True)
            return {}
        leave_unsaved_work(folder / spec["file"], spec["text"])
    if args.prepare_only:
        print(f"Données prêtes dans {folder}")
        return {}
    if (spec := scenario.get("incoming_mail")) and not await receive_mail(spec):
        return {}
    windows_before = {w.id for w in wayland.list_windows()}
    office_before = office_running()
    confirmations: list[str] = []
    times: list[float] = []
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    diagnoses: list[asyncio.Task] = []

    async def confirm(action: Action, tool) -> str:
        confirmations.append(f"{action.tool}({json.dumps(action.arguments, ensure_ascii=False)[:150]})")
        print(f"   ? confirmation demandée : {action.tool} → oui (automatique)", flush=True)
        return "yes"

    withdrawn = asyncio.Event()
    t0 = 0.0

    def on_event(kind: str, action: Action) -> None:
        if kind == "tool":
            args_text = json.dumps(action.arguments, ensure_ascii=False)
            print(f"   [{time.perf_counter() - t0:6.1f}s] → {action.tool}({args_text[:160]})", flush=True)
        else:
            times.append(time.perf_counter())
            first = action.result.replace("\n", " ⏎ ")[:200]
            print(f"   {'':9}   {'✓' if action.ok else '✗'} {first}", flush=True)
            looks = action.tool in ("read_window", "act", "press_keys", "focus_window")
            if looks and any(u in action.result for u in UNREADABLE) and len(diagnoses) < 3:
                diagnoses.append(
                    asyncio.ensure_future(diagnose(f"{stamp}-{scenario['id']}", len(diagnoses) + 1))
                )

    async def watch_banner() -> None:
        while not banner.closed:
            await asyncio.sleep(0.5)
        print("   Essai arrêté par le bouton de la fenêtre.", flush=True)
        withdrawn.set()

    via_service = scenario.get("via") == "service"
    # the request, then the requests that follow it in the same conversation (« réponds-lui »)
    steps = [{"request": scenario["request"], "voice": scenario.get("voice", [])}]
    steps += scenario.get("follow_ups", [])
    parts: list[AgentResult] = []
    async with open_agent(config, confirm=confirm) as agent:  # the service's own, or for the checks
        desktop = front_line(config)
        start = time.time()
        t0 = time.perf_counter()
        watcher = asyncio.create_task(watch_banner())
        error = ""
        try:
            if via_service and len(steps) > 1:  # the trial's conversation only, not the user's
                await asyncio.to_thread(through_service, {"request": "nouvelle conversation"}, t0)
            for n, step in enumerate(steps, 1):
                if banner.closed:
                    break
                if n > 1:
                    # the user listens to the answer (read aloud by the service) before speaking
                    said = 0.075 * len(parts[-1].answer) if via_service else 0.0
                    await asyncio.sleep(step.get("delay_s", 1.5) + said)
                    print(f"\n   --- demande {n} : {step['request']}", flush=True)
                if via_service:
                    part, asked, at = await asyncio.to_thread(through_service, step, t0)
                    confirmations += asked
                    times += at
                    desktop = "(fenêtre au premier plan jointe par le service)"
                else:
                    front = desktop if n == 1 else front_line(config)
                    part = await agent.run(
                        step["request"], on_event=on_event, desktop=front, withdrawn=withdrawn
                    )
                parts.append(part)
                if len(steps) > 1:
                    print(f"   Réponse {n} : {part.answer}", flush=True)
        except RequestWithdrawn as exc:  # stopped by the banner's button: the result so far
            parts.append(exc.args[0] if exc.args else AgentResult(steps[len(parts)]["request"]))
            error = "arrêté par l'utilisateur"
        finally:
            watcher.cancel()
        result = merged(parts)
        print(f"   Réponse : {result.answer}", flush=True)
        if result.plan:
            print(
                "   Plan : " + " ; ".join(f"{p['step']} [{p['status'] or 'à faire'}]" for p in result.plan),
                flush=True,
            )
        await asyncio.sleep(args.settle)  # windows, files and mail settle
        checker = Checker(scenario, folder, hashes, start, result, agent.hub, windows_before, parts)
        checks = await checker.run()

    RESULTS.mkdir(parents=True, exist_ok=True)
    shot = screenshot(RESULTS / f"{stamp}-{scenario['id']}.png") if args.screenshot else None
    report = {
        "scenario": scenario["id"],
        "request": " ⏵ ".join(full_requests(scenario)),
        "expected": scenario.get("expected", ""),
        "date": datetime.now().isoformat(timespec="seconds"),
        "models": result.models,
        "max_turns": config.llm.max_turns,
        "desktop": desktop,
        "answer": result.answer,
        "requests": [
            {
                "request": p.request,
                "answer": p.answer,
                "turns": p.turns,
                "duration_s": round(p.duration_s, 1),
                "actions": len(p.actions),
                "plan": p.plan,
            }
            for p in parts
        ]
        if len(parts) > 1
        else None,
        "error": result.error or error,
        "turns": result.turns,
        "duration_s": round(result.duration_s, 1),
        "llm_s": result.llm_s,
        "fallbacks": result.fallbacks,
        "confirmations": confirmations,
        "actions": [action_dict(a, t0, at) for a, at in zip(result.actions, times, strict=False)],
        "checks": checks,
        "notes": checker.notes,
        "plan": result.plan,
        "unreadable_windows": [await d for d in diagnoses],
        "screenshot": str(shot) if shot else None,
    }
    out = RESULTS / f"{stamp}-{scenario['id']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    report["file"] = out.name
    models = ", ".join(dict.fromkeys(result.models))
    print(f"   [{result.duration_s:.0f}s, {result.turns} échanges, {len(result.actions)} actions, "
          f"{len(confirmations)} confirmations, {models}]")  # fmt: skip
    for c in checks:
        print(f"   {'✅' if c['ok'] else '❌'} {c['check']} : {c['detail']}")
    print(f"   → {out.relative_to(HERE.parent)}", flush=True)
    if not args.keep:
        tidy(windows_before, office_before, recovery_before)
    return report


USER_VOICE = "fr-FR-DeniseNeural"  # the user's voice, on the speakers: not the assistant's


def speak(text: str) -> None:
    """Said on the speakers, heard by the microphone (blocks until said)."""
    subprocess.run(
        [sys.executable, "-m", "aivoicecontrol", "say", "--voice", USER_VOICE, text],
        capture_output=True, timeout=120,
    )  # fmt: skip


def through_service(scenario: dict, t0: float) -> tuple[AgentResult, list[str], list[float]]:
    """The request given to the running service (control.py), the user's voice played when it
    asks: « dictating » (a dictation asked by the request) or « question » (a confirmation)."""
    import threading

    from aivoicecontrol.control import send

    cues = [dict(c) for c in scenario.get("voice", [])]
    confirmations: list[str] = []
    speaking: list[threading.Thread] = []
    answer: dict = {}

    def fire(cue: dict, asked: str = "") -> None:
        # a question is read aloud before the answer is listened to: said after it
        time.sleep(cue.get("delay_s", 0.8) + 0.075 * len(asked))
        for text in cue["say"]:
            print(f"   🗣 « {text} »", flush=True)
            speak(text)
            time.sleep(cue.get("pause_s", 0.8))

    for event in send(scenario["request"]):
        kind = event.get("event")
        at = time.perf_counter() - t0
        if kind == "status" and (event.get("message") or event.get("stage") in ("dictating", "processing")):
            shown = event.get("message") or event.get("text")
            if shown:
                print(f"   [{at:6.1f}s] … {event['stage']} : {shown[:150]}", flush=True)
        elif kind == "question":
            confirmations.append(event["text"])
            print(f"   [{at:6.1f}s] ? {event['text']}", flush=True)
        elif kind == "answer":
            answer = event
            break
        for cue in cues:
            if cue.get("done"):
                continue
            message = str(event.get("message", ""))
            on_status = kind == "status" and cue["on"] == event.get("stage")
            starts = cue["on"] == kind or (on_status and message.startswith(cue.get("message", "")))
            if starts:
                cue["done"] = not cue.get("repeat")
                asked = event.get("text", "") if kind == "question" else ""
                thread = threading.Thread(target=fire, args=(cue, asked), daemon=True)
                thread.start()
                speaking.append(thread)
                break
    for thread in speaking:
        thread.join(60)
    result = AgentResult(scenario["request"], answer=answer.get("answer", ""), error=answer.get("error", ""))
    result.turns = answer.get("turns", 0)
    result.duration_s = answer.get("duration_s", 0.0)
    result.models = answer.get("models", [])
    result.plan = answer.get("plan") or []
    for a in answer.get("actions", []):
        result.actions.append(
            Action(
                a["tool"],
                a.get("arguments"),
                a.get("result", ""),
                a.get("ok", False),
                decision=a.get("decision", ""),
            )
        )
        said = json.dumps(a.get("arguments"), ensure_ascii=False)[:140]
        got = a.get("result", "")[:140].replace("\n", " ⏎ ")
        print(f"   → {a['tool']}({said}) {'✓' if a.get('ok') else '✗'} {got}", flush=True)
    return result, confirmations, [time.perf_counter()] * len(result.actions)


def tidy(windows_before: set[str], office_before: bool, recovery_before: set[str]) -> None:
    """Close what the trial opened. LibreOffice is stopped only when it was not running before
    (the user's documents are never closed), and its recovery of the trial's documents
    forgotten (else it shows « Récupération de document » at its next start)."""
    if not office_before:
        stop_office()
        forget_recovery(recovery_before)
    for w in wayland.list_windows():
        if w.id not in windows_before and w.app_id != BANNER_ID and "libreoffice" not in w.app_id.lower():
            with contextlib.suppress(wayland.WindowsUnavailable):
                wayland.close(w.id)
    time.sleep(1)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ids", nargs="*", help="scenarios to run (all by default)")
    p.add_argument("--list", action="store_true")
    p.add_argument("--model", action="append", help="model(s) to use, in order (else the configuration)")
    p.add_argument("--max-turns", type=int)
    p.add_argument("--settle", type=float, default=3.0, help="seconds to wait before the checks")
    p.add_argument("--keep", action="store_true", help="leave the opened windows")
    p.add_argument("--screenshot", action="store_true", help="screenshot at the end of each scenario")
    p.add_argument("--prepare-only", action="store_true", help="build the test data only")
    p.add_argument("--no-banner", action="store_true")
    p.add_argument(
        "--compare", metavar="M1,M2,…",
        help="models separated by commas: the scenarios with each model alone (no fallback), then a "
        "summary table; the scenarios through the service are left out (its own model)",
    )  # fmt: skip
    p.add_argument(
        "--keep-permissions", action="store_true",
        help="with --compare: each model's own permissions (else risky tools « confirm » for all, "
        "answered yes: the same plan and confirmation rules for every model)",
    )  # fmt: skip
    args = p.parse_args()

    data = json.loads(SCENARIOS.read_text())
    scenarios = data["scenarios"]
    if args.list:
        for s in scenarios:
            print(f"{s['id']:18} {' ⏵ '.join(full_requests(s))}")
        return 0
    chosen = [s for s in scenarios if not args.ids or s["id"] in args.ids]
    if not chosen:
        print("aucun scénario de ce nom", file=sys.stderr)
        return 2
    config = load_config()
    if args.model:
        config.llm.models = args.model
    if args.max_turns:
        config.llm.max_turns = args.max_turns
    folder = test_folder(data)
    if args.compare:
        args.compare = [m.strip() for m in args.compare.split(",") if m.strip()]
        ids = {s["id"] for s in scenarios}
        if wrong := [m for m in args.compare if m in ids or "/" not in m]:
            print(f"pas des modèles (« fournisseur/modèle » attendu) : {', '.join(wrong)}", file=sys.stderr)
            return 2
        left_out = [s["id"] for s in chosen if s.get("via") == "service"]
        chosen = [s for s in chosen if s.get("via") != "service"]
        if left_out:
            print(f"Laissés de côté (par le service, son propre modèle) : {', '.join(left_out)}")
    runs = [(s, m) for m in (args.compare or [None]) for s in chosen]

    async def all_runs() -> list[dict]:
        reports = []
        with (
            Banner(f"Essai de l'assistant : {len(runs)} commande(s). Ni clavier ni souris.")
            if not (args.no_banner or args.prepare_only)
            else _Null() as banner
        ):
            for s, model in runs:
                if getattr(banner, "closed", False):
                    break
                if model is not None:
                    print(f"\n##### modèle {model}", flush=True)
                with trial_macros(s):
                    report = await run_scenario(s, model_config(config, model, args), args, folder, banner)
                if model is not None and report:
                    reports.append(report | {"model": model})
        return reports

    reports = asyncio.run(all_runs())
    if args.compare:
        print_comparison(reports, chosen, args.compare)
    return 0


def model_config(config, model: str | None, args):
    """The configuration for one model of a comparison: that model alone (a fallback would mix
    models), and the same permissions for all unless asked otherwise."""
    if model is None:
        return config
    config = copy.deepcopy(config)
    config.llm.models = [model]
    if not args.keep_permissions:
        profile = dict(config.permissions.models.get(model, {}))
        profile.pop("tools", None)
        profile.pop("categories", None)
        config.permissions.models[model] = profile | {"risky": "confirm"}
    return config


def print_comparison(reports: list[dict], scenarios: list[dict], models: list[str]) -> None:
    """Scenario × model: checks passed, time, exchanges; saved with the runs' files."""
    rows = []
    for r in reports:
        passed = sum(c["ok"] for c in r["checks"])
        rows.append({
            "scenario": r["scenario"], "model": r["model"], "passed": passed, "checks": len(r["checks"]),
            "duration_s": r["duration_s"], "turns": r["turns"], "actions": len(r["actions"]),
            "confirmations": len(r["confirmations"]), "error": r["error"],
            "models_used": sorted(set(r["models"])), "file": r.get("file", ""),
        })  # fmt: skip
    short = {m: m.split("/")[-1].removesuffix(":free")[:22] for m in models}
    print("\n" + f"{'scénario':18}" + "".join(f"{short[m]:>26}" for m in models))
    for s in scenarios:
        line = f"{s['id']:18}"
        for m in models:
            row = next((x for x in rows if x["scenario"] == s["id"] and x["model"] == m), None)
            cell = "—" if row is None else (
                f"{row['passed']}/{row['checks']} {row['duration_s']:.0f}s {row['turns']}éch"
                + (" ERR" if row["error"] else "")
            )  # fmt: skip
            line += f"{cell:>26}"
        print(line)

    def total(m: str) -> str:
        mine = [x for x in rows if x["model"] == m]
        return f"{sum(x['passed'] for x in mine)}/{sum(x['checks'] for x in mine)}"

    totals = "".join(f"{total(m):>26}" for m in models)
    print(f"{'total':18}{totals}")
    out = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}-compare.json"
    out.write_text(json.dumps({"models": models, "rows": rows}, ensure_ascii=False, indent=1))
    print(f"→ {out.relative_to(HERE.parent)}", flush=True)


class _Null:
    closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


if __name__ == "__main__":
    sys.exit(main())
