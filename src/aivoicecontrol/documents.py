"""Text documents read and corrected from their file, not through the screen.

A word processor's window only shows a part of the document, and the clipboard loses the
formatting: here the document's XML is read (OpenDocument ``content.xml``, Word
``word/document.xml``) and a corrected copy is written by changing only the bytes of the
corrected text. Everything else, styles, bold or italic passages, lists, images, stays exactly
as it was. A passage spread over several formatted pieces (« très **intéressé** ») takes the
formatting of its first piece.

Other formats (.doc, .rtf…) are converted by LibreOffice: read as text, corrected into an
OpenDocument copy. LibreOffice runs with a profile of its own (``soffice_convert``): the
conversion works while the user's LibreOffice is open, and never touches its documents.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat

from aivoicecontrol.appdirs import cache_dir

TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
DRAW_NS = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"

EDITABLE = {".odt": "content.xml", ".ott": "content.xml", ".docx": "word/document.xml"}
PLAIN = {".txt", ".md", ".markdown", ".text"}
CONVERTED = {".doc", ".rtf", ".fodt", ".wpd", ".sxw", ".docm", ".dotx", ".dot", ".pages", ".abw"}
SUPPORTED = set(EDITABLE) | PLAIN | CONVERTED

COPY_MARK = "corrigé"
SOFFICE_TIMEOUT_S = 90


class DocumentError(Exception):
    """A message for the user (French), the document could not be read or written."""


# --- the XML's text, with where each piece lies in the file -----------------------------------


@dataclass
class Piece:
    """Text of a paragraph: a run of characters in the file (``raw`` bytes span, editable) or a
    fixed character written as an element (a tab, a line break, repeated spaces)."""

    text: str
    start: int = -1  # bytes span in the XML (runs only)
    end: int = -1
    tag: int = -1  # Word: start of the <w:t> tag (to add xml:space="preserve")
    preserve: bool = True

    @property
    def editable(self) -> bool:
        return self.start >= 0


@dataclass
class Paragraph:
    pieces: list[Piece] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.pieces)


class _Reader:
    """One pass of expat over the XML: the paragraphs and their pieces, in document order."""

    def __init__(self, data: bytes, word: bool) -> None:
        self.data, self.word = data, word
        self.paragraphs: list[Paragraph] = []
        self.open: list[Paragraph] = []  # paragraphs being read (a frame's text inside one)
        self.stack: list[str] = []  # element names, "uri local"
        self.run: Piece | None = None
        self.skip = 0  # depth inside an element whose text is not the paragraph's (note mark…)
        self.parser = expat.ParserCreate(namespace_separator=" ")
        self.parser.buffer_text = False
        p = self.parser
        p.StartElementHandler = self.start
        p.EndElementHandler = self.end
        p.CharacterDataHandler = self.chars
        p.CommentHandler = lambda _data: self.close_run()
        p.ProcessingInstructionHandler = lambda _target, _data: self.close_run()
        p.StartCdataSectionHandler = self.close_run
        p.EndCdataSectionHandler = self.close_run
        self.wt_tag = -1
        self.wt_preserve = False

    def read(self) -> list[Paragraph]:
        try:
            self.parser.Parse(self.data, True)
        except expat.ExpatError as exc:
            raise DocumentError(f"contenu du document illisible ({exc})") from exc
        return self.paragraphs

    def close_run(self) -> None:
        if self.run is not None:
            self.run.end = self.parser.CurrentByteIndex
            self.run = None

    def is_paragraph(self, name: str) -> bool:
        return name in (f"{W_NS} p",) if self.word else name in (f"{TEXT_NS} p", f"{TEXT_NS} h")

    def start(self, name: str, attrs: dict[str, str]) -> None:
        self.close_run()
        self.stack.append(name)
        if self.skip:
            self.skip += 1
            return
        if self.is_paragraph(name):
            paragraph = Paragraph()
            self.paragraphs.append(paragraph)
            self.open.append(paragraph)
            return
        if not self.open:
            return
        current = self.open[-1]
        if self.word:
            local = name.removeprefix(f"{W_NS} ")
            if local == "t":
                self.wt_tag = self.parser.CurrentByteIndex
                self.wt_preserve = attrs.get(f"{XML_NS} space") == "preserve"
            elif local == "tab":
                current.pieces.append(Piece("\t"))
            elif local in ("br", "cr"):
                current.pieces.append(Piece("\n"))
            elif local in ("delText", "instrText", "footnoteReference", "endnoteReference"):
                self.skip = 1
        else:
            local = name.removeprefix(f"{TEXT_NS} ")
            if local == "s":
                current.pieces.append(Piece(" " * int(attrs.get(f"{TEXT_NS} c", "1") or 1)))
            elif local == "tab":
                current.pieces.append(Piece("\t"))
            elif local == "line-break":
                current.pieces.append(Piece("\n"))
            elif local in ("note-citation", "tracked-changes") or not name.startswith((TEXT_NS, DRAW_NS)):
                # a note's number, deleted text kept for tracking, a comment (office:annotation),
                # an image's description…: not part of the paragraph. A frame's or a note's own
                # paragraphs are read as paragraphs of their own.
                self.skip = 1

    def end(self, name: str) -> None:
        self.close_run()
        self.stack.pop()
        if self.skip:
            self.skip -= 1
            return
        if self.is_paragraph(name) and self.open:
            self.open.pop()

    def chars(self, data: str) -> None:
        if self.skip or not self.open:
            return
        if self.word and (not self.stack or self.stack[-1] != f"{W_NS} t"):
            return  # Word: text only in <w:t>, the rest is layout whitespace
        if self.run is None:
            self.run = Piece("", start=self.parser.CurrentByteIndex)
            if self.word:
                self.run.tag, self.run.preserve = self.wt_tag, self.wt_preserve
            self.open[-1].pieces.append(self.run)
        self.run.text += data


def read_paragraphs(xml: bytes, *, word: bool = False) -> list[Paragraph]:
    return _Reader(xml, word).read()


# --- corrections ------------------------------------------------------------------------------

_FOLD = str.maketrans({"’": "'", "‘": "'", " ": " ", " ": " ", " ": " ", "ʼ": "'"})


def fold(text: str) -> str:
    """Same length: apostrophes and non-breaking spaces made plain, for matching only."""
    return text.translate(_FOLD)


@dataclass
class Correction:
    find: str
    replace: str
    paragraph: int | None = None  # number as read (read_document), when the passage is not unique
    all: bool = False  # every occurrence (the same mistake repeated)


@dataclass
class Outcome:
    done: list[tuple[Correction, int]] = field(default_factory=list)  # with occurrences changed
    failed: list[tuple[Correction, str]] = field(default_factory=list)  # with the reason


def numbered(paragraphs: list[Paragraph]) -> list[tuple[int, Paragraph]]:
    """Non-empty paragraphs with their number as shown to the model (from 1)."""
    shown = [p for p in paragraphs if p.text.strip()]
    return list(enumerate(shown, start=1))


def _occurrences(text: str, find: str) -> list[int]:
    """Where ``find`` is in ``text``: as written, else whatever the case (« la sortie » for « La
    sortie » at the start of a sentence)."""
    for hay, needle in ((fold(text), fold(find)), (fold(text).lower(), fold(find).lower())):
        if len(hay) != len(text) or not needle:
            continue  # a letter whose lower case is longer (rare): positions would shift
        found, i = [], hay.find(needle)
        while i >= 0:
            found.append(i)
            i = hay.find(needle, i + len(needle))
        if found:
            return found
    return []


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def apply_corrections(
    xml: bytes, corrections: list[Correction], *, word: bool = False
) -> tuple[bytes, Outcome]:
    """The XML with the corrections made in its text runs, and what was done."""
    paragraphs = numbered(read_paragraphs(xml, word=word))
    outcome = Outcome()
    edits: dict[int, list[tuple[int, int, str]]] = {}  # paragraph number -> (start, end, new)
    for c in corrections:
        if not c.find:
            outcome.failed.append((c, "passage à corriger vide"))
            continue
        if c.paragraph is not None and not 1 <= c.paragraph <= len(paragraphs):
            outcome.failed.append((c, f"pas de paragraphe n° {c.paragraph}"))
            continue
        where = [(n, p) for n, p in paragraphs if c.paragraph in (None, n)]
        hits = [(n, i) for n, p in where for i in _occurrences(p.text, c.find)]
        if not hits:
            outcome.failed.append((c, "introuvable (recopier le passage exact de read_document)"))
            continue
        if len(hits) > 1 and not c.all:
            numbers = sorted({n for n, _ in hits})
            why = (
                f"{len(hits)} endroits (paragraphes {', '.join(map(str, numbers))}) : ajouter des mots "
                "autour, donner paragraph, ou all=true si c'est la même faute partout"
            )
            outcome.failed.append((c, why))
            continue
        accepted = 0
        for n, i in hits:
            paragraph = paragraphs[n - 1][1]
            s, e, new = _narrowed(paragraph.text[i : i + len(c.find)], c.replace, i)
            taken = edits.setdefault(n, [])
            if any((s < te and ts < e) or s == e == ts for ts, te, _ in taken):
                continue  # overlaps another correction
            if _locate(paragraph, s, e) is None:
                continue  # crosses a tab, a line break or repeated spaces
            taken.append((s, e, new))
            accepted += 1
        if accepted:
            outcome.done.append((c, accepted))
        else:
            outcome.failed.append(
                (c, "passage qui chevauche une autre correction, ou une tabulation / un saut de ligne")
            )
    patches: list[tuple[int, int, bytes]] = []
    for n, spans in edits.items():
        patches += _patches(paragraphs[n - 1][1], spans, xml, word)
    out = bytearray(xml)
    for start, end, raw in sorted(patches, key=lambda p: (-p[0], -p[1])):
        out[start:end] = raw
    return bytes(out), outcome


def _narrowed(old: str, new: str, at: int) -> tuple[int, int, str]:
    """Only what differs: « très intéressé par » → « très intéressés par » is an « s » added
    after « intéressé », which keeps the bold of the word. Compared without apostrophe or
    non-breaking space differences, and without case, which stay as in the document (« la
    sortie a était » given for « La sortie a était »), unless the case is what is corrected."""
    for a, b in ((fold(old).lower(), fold(new).lower()), (fold(old), fold(new))):
        pre = 0
        while pre < min(len(a), len(b)) and a[pre] == b[pre]:
            pre += 1
        suf = 0
        while suf < min(len(a), len(b)) - pre and a[-1 - suf] == b[-1 - suf]:
            suf += 1
        if pre + suf < len(a) or len(b) != len(a):
            break  # something else than the case differs
    return at + pre, at + len(old) - suf, new[pre : len(new) - suf]


def _locate(paragraph: Paragraph, s: int, e: int) -> list[tuple[int, int, int]] | None:
    """The runs a change touches, as (piece index, start, end) within each; an insertion goes
    at the end of the run before it (« intéressé » + « s » stays bold). None when a fixed
    piece (tab, line break, repeated spaces) is in the way."""
    pos, found = 0, []
    for k, piece in enumerate(paragraph.pieces):
        p_end = pos + len(piece.text)
        if s == e:
            if pos < s <= p_end or (s == 0 and pos == 0):
                return [(k, s - pos, s - pos)] if piece.editable else None
        elif p_end > s and pos < e:
            if not piece.editable:
                return None
            found.append((k, max(s, pos) - pos, min(e, p_end) - pos))
        pos = p_end
    if s == e and not paragraph.pieces:
        return None
    return found or None


def _patches(
    paragraph: Paragraph, spans: list[tuple[int, int, str]], xml: bytes, word: bool
) -> list[tuple[int, int, bytes]]:
    """New bytes for each run changed: the new text goes in the first run of the passage, the
    rest of the passage is taken out of the following runs."""
    texts = {k: piece.text for k, piece in enumerate(paragraph.pieces)}
    changed: set[int] = set()
    for s, e, new in sorted(spans, key=lambda sp: (-sp[0], -sp[1])):  # from the end: offsets stay valid
        for j, (k, a, b) in enumerate(_locate(paragraph, s, e) or []):
            texts[k] = texts[k][:a] + (new if j == 0 else "") + texts[k][b:]
            changed.add(k)
    patches = []
    for k in changed:
        piece, text = paragraph.pieces[k], texts[k]
        patches.append((piece.start, piece.end, _escape(text).encode()))
        tag = piece.tag
        if (
            word
            and not piece.preserve
            and tag >= 0
            and text != text.strip()
            and xml[tag : tag + 4] == b"<w:t"
        ):
            patches.append((tag + 4, tag + 4, b' xml:space="preserve"'))
    return patches


# --- files ------------------------------------------------------------------------------------


def soffice_profile() -> Path:
    return cache_dir() / "libreoffice-profile"


def soffice_path() -> str | None:
    """LibreOffice's program: in the PATH on Linux, where Windows registers it on Windows."""
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found is None and os.name == "nt":
        from aivoicecontrol.platform.windows.apps import program_path

        path = program_path("soffice.exe", "LibreOffice/program")
        found = str(path) if path else None
    return found


def soffice_convert(source: Path, out_dir: Path, target: str) -> Path:
    """Convert with LibreOffice (``target``: « pdf », « odt », « txt:Text (encoded):UTF8 »)."""
    soffice = soffice_path()
    if soffice is None:
        raise DocumentError("LibreOffice n'est pas installé : conversion impossible")
    cmd = [
        soffice, f"-env:UserInstallation={soffice_profile().as_uri()}", "--headless", "--norestore",
        "--convert-to", target, "--outdir", str(out_dir), str(source),
    ]  # fmt: skip
    try:
        subprocess.run(cmd, capture_output=True, timeout=SOFFICE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired as exc:
        raise DocumentError("LibreOffice n'a pas fini la conversion à temps") from exc
    out = out_dir / f"{source.stem}.{target.split(':')[0]}"
    if not out.exists():
        raise DocumentError(f"LibreOffice n'a pas pu convertir « {source.name} »")
    return out


def check_supported(path: Path) -> None:
    if not path.is_file():
        raise DocumentError(f"« {path.name} » n'est pas un fichier")
    if path.suffix.lower() not in SUPPORTED:
        kinds = ", ".join(sorted(s.lstrip(".") for s in SUPPORTED))
        raise DocumentError(
            f"format non pris en charge ({path.suffix or 'sans extension'}) ; formats : {kinds}"
        )


def paragraphs_of(path: Path) -> list[str]:
    """The non-empty paragraphs of a document, in order (the numbers used by corrections)."""
    check_supported(path)
    suffix = path.suffix.lower()
    if suffix in EDITABLE:
        xml = _member(path, EDITABLE[suffix])
        return [p.text for _, p in numbered(read_paragraphs(xml, word=suffix == ".docx"))]
    if suffix in PLAIN:
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        with tempfile.TemporaryDirectory(prefix="aivc-doc-") as tmp:
            text = soffice_convert(path, Path(tmp), "txt:Text (encoded):UTF8").read_text(
                errors="replace", encoding="utf-8-sig"
            )  # LibreOffice on Windows starts it with a byte order mark
    return [line for line in text.splitlines() if line.strip()]


def _member(path: Path, name: str) -> bytes:
    try:
        with zipfile.ZipFile(path) as z:
            return z.read(name)
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        raise DocumentError(f"« {path.name} » est abîmé ou n'est pas un vrai {path.suffix} ({exc})") from exc


def free_name(folder: Path, stem: str, suffix: str) -> Path:
    """``stem`` + ``suffix`` in ``folder``, numbered when taken: « x (corrigé 2).odt »."""
    candidate = folder / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        m = re.fullmatch(r"(.*) \((.*)\)", stem)
        numbered_stem = f"{m[1]} ({m[2]} {n})" if m else f"{stem} ({n})"
        candidate = folder / f"{numbered_stem}{suffix}"
        n += 1
    return candidate


def corrected_name(path: Path, suffix: str | None = None) -> Path:
    stem = re.sub(rf" \({COPY_MARK}(?: \d+)?\)$", "", path.stem)  # a copy's copy: not « (corrigé) (corrigé) »
    return free_name(path.parent, f"{stem} ({COPY_MARK})", suffix or path.suffix)


def write_corrected_copy(path: Path, corrections: list[Correction]) -> tuple[Path | None, Outcome]:
    """A corrected copy next to ``path`` (never changed); None when no correction applies."""
    check_supported(path)
    suffix = path.suffix.lower()
    if suffix in PLAIN:
        return _plain_copy(path, corrections)
    with tempfile.TemporaryDirectory(prefix="aivc-doc-") as tmp:
        source = path
        if suffix not in EDITABLE:  # .doc, .rtf…: through an OpenDocument copy
            source, suffix = soffice_convert(path, Path(tmp), "odt"), ".odt"
        member = EDITABLE[suffix]
        xml, outcome = apply_corrections(_member(source, member), corrections, word=suffix == ".docx")
        if not outcome.done:
            return None, outcome
        dest = corrected_name(path, suffix if suffix != path.suffix.lower() else path.suffix)
        partial = dest.with_name(f".{dest.name}.part")
        try:
            with zipfile.ZipFile(source) as zin, zipfile.ZipFile(partial, "w") as zout:
                for info in zin.infolist():  # same order, same compression: « mimetype » first, stored
                    zout.writestr(info, xml if info.filename == member else zin.read(info.filename))
            shutil.copystat(path, partial)
            os.utime(partial)  # the copy is new: the most recent document
            partial.rename(dest)
        finally:
            partial.unlink(missing_ok=True)
    return dest, outcome


def _plain_copy(path: Path, corrections: list[Correction]) -> tuple[Path | None, Outcome]:
    lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    shown = [i for i, line in enumerate(lines) if line.strip()]
    paragraphs = [Paragraph([Piece(lines[i], start=0, end=0)]) for i in shown]
    outcome = Outcome()
    for c in corrections:
        where = [(n, p) for n, p in enumerate(paragraphs, 1) if c.paragraph in (None, n)]
        hits = [(n, i) for n, p in where for i in _occurrences(p.text, c.find)] if c.find else []
        if not hits:
            outcome.failed.append((c, "introuvable (recopier le passage exact de read_document)"))
        elif len(hits) > 1 and not c.all:
            outcome.failed.append(
                (c, f"{len(hits)} endroits : ajouter des mots autour, paragraph ou all=true")
            )
        else:
            for n, i in sorted(hits, key=lambda h: -h[1]):
                p = paragraphs[n - 1].pieces[0]
                p.text = p.text[:i] + c.replace + p.text[i + len(c.find) :]
            outcome.done.append((c, len(hits)))
    if not outcome.done:
        return None, outcome
    for i, paragraph in zip(shown, paragraphs, strict=True):
        lines[i] = paragraph.text
    dest = corrected_name(path)
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest, outcome


def export_pdf(path: Path) -> Path:
    """The PDF of a document, next to it (« x.pdf », numbered when taken)."""
    if not path.is_file():
        raise DocumentError(f"« {path.name} » n'est pas un fichier")
    if path.suffix.lower() == ".pdf":
        raise DocumentError("c'est déjà un PDF")
    dest = free_name(path.parent, path.stem, ".pdf")
    with tempfile.TemporaryDirectory(prefix="aivc-pdf-") as tmp:
        out = soffice_convert(path, Path(tmp), "pdf")
        shutil.move(out, dest)
    return dest
