"""Gather the texts to translate and bring the catalogs up to date (src/aivoicecontrol/translations).

    uv run python scripts/i18n.py            # messages.pot and every <language>.po updated
    uv run python scripts/i18n.py --missing  # the texts still to translate, per language

The texts are found in the code's ``tr("…")``, ``N_("…")`` and ``ntr("…", "…", n)``. In
each ``.po``, a translation already made is kept, a new text is added untranslated, a text no
longer in the code is dropped. ``messages.pot`` gives the English translation of each text as a
note, for a translator who does not read French.
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "aivoicecontrol"
FOLDER = SOURCE / "translations"
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.translations import parse_po  # noqa: E402

FUNCTIONS = {"tr": 1, "N_": 1, "ntr": 2}
PLURAL_FORMS = {"en": "nplurals=2; plural=(n != 1);", "nl": "nplurals=2; plural=(n != 1);"}


@dataclass
class Message:
    msgid: str
    plural: str = ""
    places: list[str] = field(default_factory=list)


class Problem(Exception):
    pass


def extract(source: Path = SOURCE) -> dict[str, Message]:
    """The texts to translate, in the order they are first met."""
    found: dict[str, Message] = {}
    problems = []
    for path in sorted(source.rglob("*.py")):
        relative = path.relative_to(source.parent).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            count = FUNCTIONS.get(node.func.id)
            if count is None:
                continue
            args = node.args[:count]
            if len(args) < count or not all(
                isinstance(a, ast.Constant) and isinstance(a.value, str) for a in args
            ):
                # « tr(label) »: a text marked elsewhere with N_; an f-string would never be found
                if any(isinstance(a, ast.JoinedStr) for a in args):
                    problems.append(f"{relative}:{node.lineno}: f-string in {node.func.id}()")
                continue
            msgid = args[0].value
            message = found.setdefault(msgid, Message(msgid))
            if count == 2:
                message.plural = args[1].value
            message.places.append(f"{relative}:{node.lineno}")
    if problems:
        raise Problem("\n".join(problems))
    return found


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
    lines = escaped.split("\n")
    parts = [line + "\\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    if len(parts) <= 1 and len(escaped) < 70:
        return f'"{parts[0] if parts else ""}"'
    return '""\n' + "\n".join(f'"{p}"' for p in parts)


def _entry(message: Message, translation: str | tuple[str, ...], notes: list[str]) -> str:
    lines = [f"#. {note}" for note in notes]
    lines.append("#: " + " ".join(message.places[:3]))
    if "{" in message.msgid or "%" in message.msgid:
        lines.append("#, python-brace-format" if "{" in message.msgid else "#, python-format")
    lines.append(f"msgid {_quote(message.msgid)}")
    if message.plural:
        forms = translation if isinstance(translation, tuple) else ("", "")
        lines.append(f"msgid_plural {_quote(message.plural)}")
        lines += [f"msgstr[{i}] {_quote(form)}" for i, form in enumerate(forms or ("", ""))]
    else:
        lines.append(f"msgstr {_quote(translation if isinstance(translation, str) else '')}")
    return "\n".join(lines)


def _header(language: str) -> str:
    plural = PLURAL_FORMS.get(language, "nplurals=2; plural=(n != 1);")
    fields = [
        "Project-Id-Version: AIVoiceControl",
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=UTF-8",
        "Content-Transfer-Encoding: 8bit",
        f"Language: {language}",
        f"Plural-Forms: {plural}",
    ]
    return 'msgid ""\nmsgstr ""\n' + "\n".join(f'"{f}\\n"' for f in fields)


def write_catalog(path: Path, language: str, messages: dict[str, Message], english: dict) -> None:
    old, _ = parse_po(path.read_text(encoding="utf-8")) if path.exists() else ({}, {})
    parts = [_header(language)]
    for msgid, message in messages.items():
        translation = old.get(msgid, ("", "") if message.plural else "")
        notes = []
        if language != "en" and english.get(msgid):
            shown = english[msgid] if isinstance(english[msgid], str) else english[msgid][0]
            notes.append("en: " + shown.replace("\n", "\\n"))
        parts.append(_entry(message, translation, notes))
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def write_template(path: Path, messages: dict[str, Message], english: dict) -> None:
    parts = [_header("")]
    for msgid, message in messages.items():
        notes = []
        if english.get(msgid):
            shown = english[msgid] if isinstance(english[msgid], str) else english[msgid][0]
            notes.append("en: " + shown.replace("\n", "\\n"))
        parts.append(_entry(message, ("", "") if message.plural else "", notes))
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def missing(language: str, messages: dict[str, Message]) -> list[str]:
    path = FOLDER / f"{language}.po"
    done, _ = parse_po(path.read_text(encoding="utf-8")) if path.exists() else ({}, {})

    def translated(found) -> bool:
        return bool(found) if isinstance(found, str) else bool(found) and all(found)

    return [m for m in messages if not translated(done.get(m))]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--missing", action="store_true", help="list the texts still to translate")
    args = parser.parse_args()
    try:
        messages = extract()
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 1
    languages = sorted(p.stem for p in FOLDER.glob("*.po"))
    if args.missing:
        for language in languages:
            left = missing(language, messages)
            print(f"{language}: {len(left)} of {len(messages)} to translate")
            for msgid in left:
                print("   ", msgid.replace("\n", "\\n"))
        return 0
    english_path = FOLDER / "en.po"
    write_catalog(english_path, "en", messages, {})
    english, _ = parse_po(english_path.read_text(encoding="utf-8"))
    for language in languages:
        if language != "en":
            write_catalog(FOLDER / f"{language}.po", language, messages, english)
    write_template(FOLDER / "messages.pot", messages, english)
    print(f"{len(messages)} texts; catalogs: {', '.join(languages) or 'en'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
