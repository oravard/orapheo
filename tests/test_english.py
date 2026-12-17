"""English (i18n/en.py): dictation, hands-free commands, confirmations, cheat sheet, quick paths."""

from datetime import datetime
from pathlib import Path

import pytest

from aivoicecontrol.agent.agent import system_prompt
from aivoicecontrol.agent.conversation import is_forget_request
from aivoicecontrol.agent.quick import QuickPaths
from aivoicecontrol.desktop.applications import App
from aivoicecontrol.dictation.postprocess import DictationFormatter
from aivoicecontrol.help import HelpCatalog
from aivoicecontrol.i18n import get_rules
from aivoicecontrol.wake.names import answer_kind, is_cancel, is_phrase
from aivoicecontrol.wake.turn import natural_ending, unfinished

EN = get_rules("en")


@pytest.mark.parametrize(
    ("said", "typed"),
    [
        ("Hello comma how are you question mark", "Hello, how are you? "),
        ("dear John comma new line thanks period", "Dear John,\nThanks. "),
        ("the period of time was long full stop", "The period of time was long. "),
        ("he said open quotes yes close quotes period", "He said “yes”. "),
        ("first item semicolon second item exclamation mark", "First item; second item! "),
    ],
)
def test_spoken_punctuation(said, typed):
    assert DictationFormatter("en", "dictee").format(said).text == typed


def test_whisper_hallucinations_dropped():
    assert DictationFormatter("en", "auto").format("Thank you for watching.").text == ""


def test_edit_commands():
    f = DictationFormatter("en", "dictee")
    f.format("hello world period")
    assert f.format("delete the last word").backspaces > 0


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Yes.", "yes"),
        ("Yeah, go ahead.", "yes"),
        ("Okay, thanks.", "yes"),
        ("No.", "no"),
        ("Yes, wait, no.", "no"),
        ("Never mind.", "no"),
        ("Don't.", "no"),
        ("The weather is nice.", None),
    ],
)
def test_spoken_answers(text, kind):
    assert answer_kind(text, EN, "Jarvis") == kind


@pytest.mark.parametrize(
    "text", ["Never mind.", "Open the browser, no, never mind.", "Stop!", "Cancel that, please."]
)
def test_cancel(text):
    assert is_cancel(text, EN)


def test_not_a_cancel():
    assert not is_cancel("Check whether the flight is cancelled.", EN)


def test_listening_and_dictation_phrases():
    assert is_phrase("Stop listening, please.", EN.stop_listening, EN.politeness)
    assert is_phrase("Start listening.", EN.resume_listening, EN.politeness)
    assert is_phrase("Dictation.", EN.dictation_start, EN.politeness)
    assert is_phrase("I'm done.", EN.dictation_end, EN.politeness)
    assert is_forget_request("New conversation")


def test_end_of_a_request():
    assert unfinished("Open the folder and", EN)
    assert unfinished("Send it to", EN)
    assert not unfinished("Close it", EN)
    assert natural_ending("Open the browser, please", EN)


def test_every_phrase_shown_is_a_command():
    known = (
        EN.dictation_start
        + EN.dictation_end
        + EN.dictation_cancel
        + tuple(EN.voice_commands)
        + tuple(" ".join(p) for p in EN.edit_commands)
        + EN.cancel_phrases
        + EN.stop_listening
        + EN.resume_listening
        + EN.help_requests
    )
    for entry in EN.help_entries:
        if not entry.phrase.startswith("{name}, ") or "…" in entry.phrase:
            continue
        said = entry.phrase.removeprefix("{name}, ")
        assert is_phrase(said, known) or is_forget_request(said), said
    assert is_phrase("Start listening", EN.resume_listening)


@pytest.mark.parametrize(
    ("question", "phrase"),
    [
        ("How do I delete a word?", "Jarvis, delete the last word"),
        ("How do I stop the dictation?", "Jarvis, I'm done"),
        ("What's the command to finish the dictation?", "Jarvis, I'm done"),
        ("How do I delete the last sentence?", "Jarvis, delete the sentence"),
        ("How can I start a dictation?", "Jarvis, dictation"),
        ("What do I say to put a comma?", "Comma, period, new line…"),
        ("How do I switch to automatic punctuation?", "Jarvis, automatic punctuation"),
        ("How do I stop the reading?", "Jarvis, never mind"),
        ("How do I make you stop listening?", "Jarvis, stop listening"),
        ("How do I start a new conversation?", "Jarvis, new conversation"),
    ],
)
def test_question_about_a_command(question, phrase):
    catalog = HelpCatalog(EN, "Jarvis", dictation_key="KEY_RIGHTCTRL", command_key="KEY_RIGHTSHIFT")
    asked = catalog.request(question)
    assert asked is not None and not asked.general
    assert asked.item.phrase == phrase
    assert asked.item.answer


def test_help_requested():
    catalog = HelpCatalog(EN, "Jarvis")
    asked = catalog.request("Jarvis, what can I say?")
    assert asked is not None and asked.general
    assert catalog.request("How do I change the wallpaper?") is None


APPS = [
    App("org.mozilla.firefox.desktop", Path("/a/firefox.desktop"), "Firefox", "Web Browser"),
    App("org.gnome.Calculator.desktop", Path("/a/calc.desktop"), "Calculator"),
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    for folder in ("Documents", "Downloads"):
        (home / folder).mkdir(parents=True)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return home


def quick(home=Path("/nowhere"), now=datetime(2026, 12, 16, 15, 5)):
    return QuickPaths(EN, home=home, apps=lambda: APPS, windows=list, now=lambda: now)


def test_quick_time_and_date():
    assert quick().match("Jarvis, what time is it?").answer == "It is 3:05 PM."
    assert quick(now=datetime(2026, 12, 16, 9, 0)).match("What's the time?").answer == "It is 9 AM."
    assert quick().match("What day is it today?").answer == "Today is Wednesday, December 16, 2026."


@pytest.mark.parametrize(
    ("said", "tool", "arguments"),
    [
        ("Lock the screen, please.", "lock_screen", {}),
        ("Turn up the volume.", "volume", {"action": "up"}),
        ("Could you turn the sound down?", "volume", {"action": "down"}),
        ("Mute the sound.", "volume", {"action": "mute"}),
    ],
)
def test_quick_tools(said, tool, arguments):
    match = quick().match(said)
    assert match is not None and match.calls == [(tool, arguments)]


def test_quick_folder_and_app(home):
    match = quick(home).match("Can you open the Documents folder?")
    assert match is not None and match.calls == [("open_path", {"path": "~/Documents"})]
    assert match.answer == "Opening Documents."
    match = quick(home).match("Open my downloads")
    assert match is not None and match.calls == [("open_path", {"path": "~/Downloads"})]
    match = quick(home).match("Start Firefox")
    assert match is not None and match.calls == [("launch_app", {"name": "firefox"})]
    assert quick(home).match("Open Firefox on the weather page") is None


def test_prompt_asks_for_english_answers():
    prompt = system_prompt(datetime(2026, 12, 16, 9, 5), language="en")
    assert "dictées en anglais" in prompt
    assert "réponds-lui toujours en anglais" in prompt
    assert "Wednesday, December 16, 2026" in prompt
    assert "anglais" not in system_prompt(datetime(2026, 12, 16, 9, 5))
