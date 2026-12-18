"""Translations of what the user sees and hears (translations/): complete, and used."""

import re
import sys
from pathlib import Path

import pytest

from aivoicecontrol import translations
from aivoicecontrol.translations import FOLDER, load_catalog, ntr, parse_po, set_language, tr

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import i18n  # noqa: E402

# Texts whose braces are shown as such, never filled (« {numéro} » in the macros window)
LITERAL_BRACES = ("{numéro}", "{paramètre}")


@pytest.fixture(scope="module")
def qapp():
    from PySide6 import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(scope="module")
def messages():
    return i18n.extract()


def test_no_fstring_given_to_tr(messages):
    """extract() raises on « tr(f"…") »: the text would never be found in a catalog."""
    assert messages


def test_english_catalog_is_complete(messages):
    assert i18n.missing("en", messages) == []


def test_placeholders_kept(messages):
    english, _ = parse_po((FOLDER / "en.po").read_text(encoding="utf-8"))
    for msgid in messages:
        if any(b in msgid for b in LITERAL_BRACES):
            continue
        said = english[msgid]
        for form in said if isinstance(said, tuple) else (said,):  # a plural: each of its forms
            assert set(re.findall(r"\{(\w*)\}", msgid)) == set(re.findall(r"\{(\w*)\}", form)), msgid


def test_template_shows_english_for_translators():
    template = (FOLDER / "messages.pot").read_text(encoding="utf-8")
    assert "#. en: Cancel\n#: " in template


def test_language_switch():
    assert tr("Annuler") == "Annuler"
    set_language("en")
    assert translations.language() == "en"
    assert tr("Annuler") == "Cancel"
    assert tr("not in the catalog") == "not in the catalog"
    set_language("nl")  # no catalog of its own: English
    assert tr("Annuler") == "Cancel"
    set_language("fr")
    assert tr("Annuler") == "Annuler"


def test_po_reading(tmp_path):
    path = tmp_path / "xx.po"
    path.write_text(
        'msgid ""\nmsgstr ""\n"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
        '#, fuzzy\nmsgid "Flou"\nmsgstr "Fuzzy"\n\n'
        'msgid "Long"\nmsgstr ""\n"en deux "\n"morceaux\\n"\n\n'
        'msgid "{n} fichier"\nmsgid_plural "{n} fichiers"\nmsgstr[0] "{n} file"\nmsgstr[1] "{n} files"\n',
        encoding="utf-8",
    )
    catalog = load_catalog(path)
    assert catalog.text("Flou") == "Flou"  # fuzzy: not used
    assert catalog.text("Long") == "en deux morceaux\n"
    assert catalog.plural_text("{n} fichier", "{n} fichiers", 1) == "{n} file"
    assert catalog.plural_text("{n} fichier", "{n} fichiers", 3) == "{n} files"
    assert ntr("{n} fichier", "{n} fichiers", 2) == "{n} fichiers"  # French: the code's own


def test_settings_window_in_english(qapp):
    from aivoicecontrol.config import Config
    from aivoicecontrol.ui.settings import SettingsDialog

    set_language("en")
    c = Config()
    c.language = "en"
    dialog = SettingsDialog(c, microphones=["Built-in"])
    from PySide6.QtWidgets import QTabWidget

    tabs = dialog.findChild(QTabWidget)
    assert [tabs.tabText(i) for i in range(tabs.count())] == [
        "Dictation", "Transcription", "Listening", "Voice commands", "Permissions", "Desktop",
        "Controlled applications",
    ]  # fmt: skip
    assert dialog.windowTitle() == "AIVoiceControl — Settings"
    assert dialog.nonbreaking.isHidden()  # French typography
    dialog.deleteLater()


def test_confirmation_said_in_english():
    from aivoicecontrol.agent.agent import Action
    from aivoicecontrol.agent.journal import action_request
    from aivoicecontrol.dictation.service import confirm_sentence
    from aivoicecontrol.i18n import get_rules

    set_language("en")
    action = Action("trash_path", {"path": "~/Documents/draft.odt"})
    label = action_request(action)
    assert label == "move “~/Documents/draft.odt” to the trash"
    assert confirm_sentence(get_rules("en"), action, label) == (
        "Move “draft.odt” to the trash needs your permission. May I go on?"
    )
