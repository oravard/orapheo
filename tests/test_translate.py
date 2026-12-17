"""Translated dictation: the formatted text translated by the language model before typing."""

from __future__ import annotations

from aivoicecontrol.agent.llm import LlmError, LlmReply
from aivoicecontrol.config import Config
from aivoicecontrol.dictation.postprocess import DictationFormatter
from aivoicecontrol.dictation.service import DictationService
from aivoicecontrol.dictation.translate import TranslationError, Translator, clean_answer

ENGLISH = {
    "Bonjour, comment vas-tu\u202f?": "Hello, how are you?",
    "je t’appelle demain.": "I’ll call you tomorrow.",
    "Je t’appelle demain.": "I’ll call you tomorrow.",
    "À demain.": "See you tomorrow.",
}


class FakeTranslate:
    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, text: str, before: str) -> str:
        self.calls.append((text, before))
        if self.fail:
            raise TranslationError("no model")
        return ENGLISH.get(text, f"<{text}>")


def formatter(translate) -> DictationFormatter:
    f = DictationFormatter("fr", "dictee")
    f.translate, f.translate_to = translate, "en"
    return f


def test_dictation_typed_translated_with_the_text_before():
    fake = FakeTranslate()
    f = formatter(fake)
    first = f.format("bonjour virgule comment vas-tu point d'interrogation")
    assert first.text == "Hello, how are you? "
    second = f.format("je t'appelle demain point")
    assert second.text == "I’ll call you tomorrow. "
    assert fake.calls[1] == ("Je t’appelle demain.", "Hello, how are you? ")


def test_editing_commands_act_on_what_was_typed():
    f = formatter(FakeTranslate())
    f.format("bonjour virgule comment vas-tu point d'interrogation")
    typed = f.format("à demain point").text
    assert typed == "See you tomorrow. "
    undo = f.format("annule")
    assert undo.backspaces == len(typed) and undo.text == ""


def test_punctuation_alone_not_sent_and_no_french_spacing():
    fake = FakeTranslate()
    f = formatter(fake)
    f.format("bonjour virgule comment vas-tu point d'interrogation")
    fake.calls.clear()
    edit = f.format("point d'exclamation")
    assert fake.calls == [] and " " not in edit.text and edit.text.startswith("!")


def test_untranslated_when_the_model_fails():
    f = formatter(FakeTranslate(fail=True))
    edit = f.format("à demain point")
    assert edit.text == "À demain. " and "non traduit" in edit.message


def test_a_try_on_a_copy_sends_nothing():
    fake = FakeTranslate()
    f = formatter(fake)
    assert f.copy().format("à demain point").text == "À demain. "
    assert fake.calls == []


def test_clean_answer():
    assert clean_answer("<think>hmm</think>\n<text>Hello.</text>") == "Hello."
    assert clean_answer('"Hello, John."') == "Hello, John."
    assert clean_answer("“Hello.”", "« Bonjour. »") == "“Hello.”"  # quoted when dictated
    assert clean_answer('He said "yes" and "no"') == 'He said "yes" and "no"'


class FakeLlm:
    def __init__(self, answer="Hello.", error=False):
        self.answer, self.error = answer, error
        self.sent: list[tuple[list, dict | None]] = []

    async def chat(self, messages, tools, *, extra=None):
        self.sent.append((messages, extra))
        if self.error:
            raise LlmError("No language model answered")
        return LlmReply(self.answer, [], "m", 0.1)

    async def aclose(self):
        pass


def test_translator_asks_without_reasoning_and_gives_context():
    config = Config(language="fr")
    llm = FakeLlm("<text>Thank you.</text>")
    translator = Translator(config, "en", llm=llm)
    try:
        assert translator("Merci.", "Hello John,\n") == "Thank you."
    finally:
        translator.close()
    messages, extra = llm.sent[0]
    assert "from French into English" in messages[0]["content"]
    assert messages[1]["content"] == "<before>Hello John,</before>\n<text>Merci.</text>"
    assert extra == {"reasoning": {"enabled": False}}  # OpenRouter: 0.5 s instead of 4 to 12 s


def test_translator_failure_and_other_services():
    config = Config(language="fr")
    config.llm.api_base_url = "http://localhost:11434/v1"
    llm = FakeLlm(error=True)
    translator = Translator(config, "en", llm=llm)
    try:
        try:
            translator("Merci.")
        except TranslationError:
            pass
        else:
            raise AssertionError("TranslationError expected")
    finally:
        translator.close()
    assert llm.sent[0][1] is None  # the reasoning field is OpenRouter's


def test_service_translation_switch():
    service = DictationService(Config(language="fr"), lambda s: None)
    assert service.translation == "" and service.formatter.translate is None
    service.set_translation("en")
    assert service.translation == "en" and service.formatter.translate is not None
    service.set_translation("fr")  # the language spoken: nothing to translate
    assert service.translation == "" and service.formatter.translate is None


def test_service_starts_with_the_configured_translation():
    config = Config(language="fr")
    config.dictation.translate_to = "de"
    service = DictationService(config, lambda s: None)
    assert service.translation == "de"
    service.set_translation("")
