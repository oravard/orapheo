"""Streaming dictation (dictation/stream.py): typed by whole sentences, commands after the name.

A fake Whisper reads the words in the audio itself: each word is a block of sound whose
amplitude codes it, so pauses, passes and buffers behave as with a microphone.
"""

import numpy as np
import pytest

from aivoicecontrol.audio.wav import SAMPLE_RATE
from aivoicecontrol.dictation.postprocess import DictationFormatter
from aivoicecontrol.dictation.stream import DictationEnd, StreamingDictation, StreamOptions, Word, drop_loops
from aivoicecontrol.i18n import get_rules
from aivoicecontrol.wake.vad import FRAME

WORD_S = 0.25  # a word's sound
GAP_S = 0.1  # between words of a sentence (no pause)


class Voice:
    """Codes words as sound blocks and reads them back."""

    def __init__(self):
        self.words: list[str] = []
        self.prompts: list[str | None] = []

    def code(self, word: str) -> float:
        if word not in self.words:
            self.words.append(word)
        return 0.1 + 0.001 * self.words.index(word)

    def say(self, text: str) -> np.ndarray:
        parts = []
        for word in text.split():
            parts += [np.full(int(WORD_S * SAMPLE_RATE), self.code(word), np.float32)]
            parts += [np.zeros(int(GAP_S * SAMPLE_RATE), np.float32)]
        return np.concatenate(parts)

    def transcribe(self, audio, prompt):
        self.prompts.append(prompt)
        found, i = [], 0
        while i < len(audio):
            if audio[i] == 0:
                i += 1
                continue
            j = i
            while j < len(audio) and audio[j] == audio[i]:
                j += 1
            k = round((float(audio[i]) - 0.1) / 0.001)
            if j - i > 0.1 * SAMPLE_RATE and 0 <= k < len(self.words):  # a cut word is not heard
                found.append((" " + self.words[k], i / SAMPLE_RATE, j / SAMPLE_RATE))
            i = j
        return found


class Screen:
    """The focused window: what is typed, and erased."""

    def __init__(self):
        self.text = ""

    def type_text(self, text):
        self.text += text

    def delete_backward(self, count):
        self.text = self.text[: len(self.text) - count]


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), np.float32)


class Dictation:
    def __init__(self, mode="dictee", **options):
        self.voice = Voice()
        self.screen = Screen()
        self.ends = []
        self.pieces = []
        self.stream = StreamingDictation(
            self.voice.transcribe,
            DictationFormatter("fr", mode),
            self.screen,
            get_rules("fr"),
            "Jason",
            on_typed=self.pieces.append,
            on_end=self.ends.append,
            options=StreamOptions(**options),
        )
        self.audio = np.zeros(0, np.float32)

    def feed(self, *parts):
        for part in parts:
            audio = self.voice.say(part) if isinstance(part, str) else part
            self.audio = np.concatenate([self.audio, audio])
        whole = len(self.audio) // FRAME * FRAME
        frames, self.audio = self.audio[:whole].reshape(-1, FRAME), self.audio[whole:]
        for frame in frames:
            self.stream.feed(frame, 1.0 if np.abs(frame).max() > 0 else 0.0)

    @property
    def text(self):
        text = self.screen.text.replace("\u00a0", " ").replace("\u202f", " ")
        return text.replace("\u2019", "'")


def test_a_sentence_is_typed_once_finished():
    d = Dictation()
    d.feed("bonjour virgule comment vas-tu point d'interrogation", silence(0.8))
    assert d.text == ""  # the sentence end is not confirmed yet (« point » + what?)
    d.feed(silence(0.5))
    assert d.text == "Bonjour, comment vas-tu ? "


def test_a_pause_inside_a_sentence_types_nothing():
    d = Dictation()
    d.feed("je pense que", silence(3))
    assert d.text == ""
    d.feed("la solution est simple point", silence(1.5))
    assert d.text == "Je pense que la solution est simple. "
    assert len(d.pieces) == 1


def test_the_next_words_confirm_a_sentence_end_without_waiting():
    d = Dictation()
    d.feed("il pleut point il fait froid", silence(0.6))
    assert d.text == "Il pleut. "  # « il fait » confirmed the end: no need for a second
    d.feed("ce matin point", silence(1.5))
    assert d.text == "Il pleut. Il fait froid ce matin. "


def test_a_hanging_line_break_waits_for_the_next_words():
    """« …arrivé à la ligne [pause] d'arrivée »: not a new line."""
    d = Dictation()
    d.feed("le coureur est arrivé à la ligne", silence(0.7))
    assert d.text == ""
    d.feed("d'arrivée en premier point", silence(1.5))
    assert d.text == "Le coureur est arrivé à la ligne d'arrivée en premier. "


def test_words_typed_are_not_typed_again():
    """The buffer still holds the typed sentence (no pause before what follows): skipped."""
    d = Dictation()
    d.feed("bonjour point il fait beau", silence(0.6))
    assert d.text == "Bonjour. "
    d.feed("aujourd'hui point", silence(1.5))
    assert d.text == "Bonjour. Il fait beau aujourd'hui. "


def test_prompt_is_the_text_typed_before_the_buffer():
    d = Dictation()
    d.feed("bonjour point", silence(1.5), "il fait beau point", silence(1.5))
    assert d.text == "Bonjour. Il fait beau. "
    style = DictationFormatter("fr", "dictee").prompt
    assert d.voice.prompts[0] == style
    assert d.voice.prompts[-1] == f"{style} bonjour point"  # never the words being heard


def test_c_est_fini_ends_the_dictation():
    d = Dictation()
    d.feed("bonjour point", silence(0.6), "Jason c'est fini", silence(0.6))
    assert d.text == "Bonjour. "
    assert d.ends == [DictationEnd.FINISHED]
    assert d.stream.done


def test_what_comes_before_the_end_is_typed_even_unfinished():
    d = Dictation()
    d.feed("et voilà point Jason c'est fini", silence(0.6))
    assert d.text == "Et voilà. "
    assert d.ends == [DictationEnd.FINISHED]


def test_end_said_last_inside_a_sentence():
    """« …demain matin Jason fin de dictée »: no « point », no pause before the name."""
    d = Dictation()
    d.feed("je te rappelle demain matin Jason fin de dictée", silence(0.6))
    assert d.ends == [DictationEnd.FINISHED]
    assert d.text == "Je te rappelle demain matin "


def test_end_said_twice_is_not_typed():
    """The first « Jason, fin de dictée » was not heard as a command: said again, both are in
    the next pass; the first ends the dictation, the second is not typed (10 December 2026)."""
    d = Dictation()
    d.feed("bonjour point", silence(1.5), "Jason fin de dictée Jason fin de dictée", silence(0.6))
    assert d.ends == [DictationEnd.FINISHED]
    assert d.text == "Bonjour. "


@pytest.mark.parametrize("attempt", ["fin de dictée", "j'ai son fin de dictée"])
def test_a_failed_first_attempt_is_not_typed(attempt):
    """The name lost or misheard (« j'arrête vis » for « Jarvis »), then the command again."""
    d = Dictation()
    d.feed("bonjour point", silence(1.5), attempt, silence(1.5), "Jason fin de dictée", silence(0.6))
    assert d.ends == [DictationEnd.FINISHED]
    assert d.text == "Bonjour. "


def test_a_failed_edit_attempt_is_not_typed():
    """« Jason efface… » heard « j'efface… »: said again, the last sentence is erased, not the
    attempt."""
    d = Dictation()
    d.feed("je pars demain point", silence(1.5), "j'efface la dernière phrase", silence(1.5))
    d.feed("Jason efface la dernière phrase", silence(0.6))
    assert d.text == ""
    assert not d.stream.done


def test_words_before_a_command_are_typed():
    d = Dictation()
    d.feed("bonjour point", silence(1.5), "merci beaucoup", silence(1.5), "Jason fin de dictée", silence(0.6))
    assert d.text == "Bonjour. Merci beaucoup "


def test_a_long_silence_is_not_kept_in_the_buffer():
    """37 s of silence after a sentence: the next one is not heard after it (Whisper invented
    « 1 … » on 38 s of nearly mute audio) nor typed whole as a 28 s sentence."""
    d = Dictation()
    sizes = []
    transcribe = d.voice.transcribe
    d.stream.transcribe = lambda audio, prompt: (
        sizes.append(len(audio) / SAMPLE_RATE) or transcribe(audio, prompt)
    )
    d.feed("si tu es d'accord point", silence(37), "que je compte présenter point", silence(1.5))
    assert d.text == "Si tu es d'accord. Que je compte présenter. "
    assert max(sizes[1:]) < 6


def test_a_word_cut_by_the_buffer_is_not_awaited_again():
    """« …comme ceci virgule » then « mais il aurait… »: the buffer starts inside « virgule »
    (dealt with), Whisper does not hear it again: « mais » is not skipped in its place."""
    d = Dictation()
    s = d.stream
    s._heard = [Word(" ceci", 114.8, 115.0), Word(" virgule", 115.5, 117.2)]  # end stretched over the pause
    s._buf_heard, s._buf_start = 1, 116.1
    words = [Word(" mais", 116.1, 117.6), Word(" il", 117.6, 117.8)]
    assert s._skip_heard(words) == 0
    s._buf_start = 115.4  # « virgule » whole in the buffer, written differently
    assert s._skip_heard([Word(" virgules", 115.5, 116.0), *words]) == 1


def test_command_words_spelled_close():
    d = Dictation()
    d.feed("bonjour point", silence(1.5), "Jason fin de dicté", silence(0.6))
    assert d.ends == [DictationEnd.FINISHED]


def test_laisse_tomber_drops_the_sentence_not_typed():
    d = Dictation()
    d.feed(
        "bonjour point", silence(1.5), "je serai en retard", silence(0.6), "Jason laisse tomber", silence(0.6)
    )
    assert d.text == "Bonjour. "
    assert d.ends == [DictationEnd.CANCELLED]


def test_edit_command_after_the_name():
    d = Dictation()
    d.feed("je pars demain point", silence(1.5))
    assert d.text == "Je pars demain. "
    d.feed("Jason efface la dernière phrase", silence(0.6))
    assert d.text == ""
    assert not d.stream.done
    d.feed("je pars ce soir point", silence(1.5))
    assert d.text == "Je pars ce soir. "


def test_a_real_jason_is_typed():
    d = Dictation()
    d.feed("j'ai croisé Jason hier point", silence(1.5))
    d.feed("Jason m'a prêté sa voiture point", silence(1.5))
    assert d.text == "J'ai croisé Jason hier. Jason m'a prêté sa voiture. "
    assert not d.stream.done


def test_a_name_inside_a_sentence_is_not_a_command():
    d = Dictation()
    d.feed("dis à Jason c'est fini point", silence(1.5))
    assert not d.stream.done
    assert "Jason" in d.text


def test_a_key_ends_the_dictation_typing_the_sentence():
    d = Dictation()
    d.feed("je pense que", silence(0.6))
    d.stream.finish(DictationEnd.KEY)
    assert d.text == "Je pense que "
    assert d.ends == [DictationEnd.KEY]


def test_idle_dictation_ends():
    d = Dictation(idle_s=5)
    d.feed("je pense que", silence(4))
    assert not d.stream.done
    d.feed(silence(1.5))
    assert d.ends == [DictationEnd.IDLE]
    assert d.text == "Je pense que "


def test_long_sentence_without_pause_slides():
    """Speech without a pause: after 8 s, the words two passes agree on are stable; a
    sentence end among them is typed without waiting for the pause."""
    d = Dictation()
    long_run = " ".join(f"a{i}" for i in range(10)) + " point " + " ".join(f"b{i}" for i in range(20))
    d.feed(long_run)
    assert d.text.startswith("A0 a1")  # typed before any pause
    d.feed("point", silence(1.5))
    assert d.text.endswith(" b19. ")
    assert d.text.lower().count(" b") == 20


def test_auto_mode_keeps_whisper_punctuation():
    d = Dictation(mode="auto")
    d.feed("Il pleut.", silence(1.5))
    assert d.text == "Il pleut. "


def test_drop_loops():
    words = [
        Word(f" {w}", 0, 0)
        for w in ["tiret", "le", "plan", "tiret", "le", "plan", "tiret", "le", "plan", "fin"]
    ]
    assert [w.text.strip() for w in drop_loops(words)] == ["tiret", "le", "plan", "fin"]
    words = [Word(f" {w}", 0, 0) for w in ["non", "non", "non", "bien"]]
    assert len(drop_loops(words)) == 4  # a word three times is speech


@pytest.mark.parametrize(
    "phrase", ["dictée", "Prends note.", "Mode prise de notes", "mode dictée, s'il te plaît"]
)
def test_dictation_start_phrases(phrase):
    from aivoicecontrol.wake.names import is_phrase

    rules = get_rules("fr")
    assert is_phrase(phrase, rules.dictation_start, rules.politeness)


def test_feeder_runs_the_dictation_on_its_own_thread():
    """From the keyboard: the microphone's blocks (any rate) to the dictation, until a key."""
    from aivoicecontrol.dictation.stream import StreamFeeder

    d = Dictation()
    feeder = StreamFeeder(d.stream, vad=lambda frames: (np.abs(frames).max(axis=1) > 0).astype(np.float32))
    feeder.start()
    audio = np.concatenate([d.voice.say("bonjour point"), silence(1.6), d.voice.say("je pense que")])
    for block in np.array_split(audio, 37):  # blocks of any size
        feeder.push(block, SAMPLE_RATE)
    feeder.push(silence(0.6), SAMPLE_RATE)
    feeder.stop(DictationEnd.KEY)
    feeder.join(timeout=5)
    assert d.text == "Bonjour. Je pense que "
    assert d.ends == [DictationEnd.KEY]


def test_feeder_ignores_the_assistant_voice_and_ends_with_the_dictation():
    from aivoicecontrol.dictation.stream import StreamFeeder

    d = Dictation()
    vad = lambda frames: (np.abs(frames).max(axis=1) > 0).astype(np.float32)  # noqa: E731
    busy = [True]
    feeder = StreamFeeder(d.stream, vad=vad, busy=lambda: busy[0])
    feeder.feed(d.voice.say("réponse lue point"))  # the assistant speaks: not dictated
    busy[0] = False
    feeder.feed(np.concatenate([silence(0.6), d.voice.say("Jason c'est fini"), silence(0.6)]))
    assert d.ends == [DictationEnd.FINISHED] and d.text == ""
    feeder.start()  # over already: the thread ends at once
    feeder.join(timeout=5)


def test_dictation_recording(tmp_path):
    import json
    import wave

    from aivoicecontrol.dictation.trace import StreamTrace

    d = Dictation()
    d.stream.trace = StreamTrace.create(mode="key", base=tmp_path)
    d.feed("bonjour point", silence(1.5), "Jason c'est fini", silence(0.8))
    assert d.ends == [DictationEnd.FINISHED]
    (folder,) = tmp_path.iterdir()
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds[0] == "start" and kinds[-1] == "end" and "pass" in kinds
    assert [e["text"] for e in events if e["event"] == "typed"] == ["Bonjour."]
    assert events[-1]["reason"] == "finished"
    first_pass = next(e for e in events if e["event"] == "pass")
    assert first_pass["kind"] == "pause" and first_pass["words"][0][0] == " bonjour"
    with wave.open(str(folder / "audio.wav")) as w:
        frames = w.getnframes()
    probs = np.load(folder / "probs.npy")
    assert frames == len(probs) * FRAME and len(probs) > 0


def test_a_failing_recording_does_not_stop_the_dictation(tmp_path):
    from aivoicecontrol.dictation.trace import StreamTrace

    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")  # a file where the folder should be
    d = Dictation()
    d.stream.trace = StreamTrace(blocked / "rec", mode="key")
    d.feed("bonjour point", silence(1.5))
    assert d.text == "Bonjour. "
    d.stream.finish(DictationEnd.KEY)
    assert d.ends == [DictationEnd.KEY]


def test_old_recordings_are_deleted(tmp_path):
    import os

    from aivoicecontrol.dictation.trace import prune

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    os.utime(old, (0, 0))
    prune(tmp_path, keep_days=14)
    assert not old.exists() and new.exists()


def helped(**options):
    """A dictation answering help questions: the questions answered, in ``d.helps``."""
    from aivoicecontrol.help import HelpCatalog

    d = Dictation(**options)
    catalog = HelpCatalog(get_rules("fr"), "Jason")
    d.helps = []
    d.stream.help = lambda question: catalog.request(question, dictation=True)
    d.stream.on_help = d.helps.append
    return d


def test_help_asked_during_the_dictation_is_not_typed():
    """« Jason, comment j'arrête la dictée ? »: answered, not typed; the dictation goes on."""
    d = helped()
    d.feed("bonjour point", silence(1.5), "Jason comment j'arrête la dictée ?", silence(1.5))
    d.feed("merci point", silence(1.5))
    (asked,) = d.helps
    assert asked.item.phrase == "Jason, fin de dictée"
    assert d.text == "Bonjour. Merci. " and d.ends == []


def test_help_question_ended_by_a_pause():
    """No question mark written by Whisper: the pause ends the question."""
    d = helped()
    d.feed("bonjour point", silence(1.5), "Jason comment je fais pour effacer un mot", silence(1.5))
    assert [a.item.phrase for a in d.helps] == ["Jason, efface le dernier mot"]
    assert d.text == "Bonjour. "


def test_whole_help_during_the_dictation():
    d = helped()
    d.feed("Jason aide", silence(1.5))
    (asked,) = d.helps
    assert asked.general and d.text == ""


def test_a_question_to_a_real_jason_is_typed():
    """Nothing the help knows: it is dictation (« Jason, comment vas-tu ? » in a letter)."""
    d = helped()
    d.feed("bonjour point", silence(1.5), "Jason comment vas-tu point d'interrogation", silence(1.5))
    assert d.helps == [] and d.text.startswith("Bonjour. Jason") and "comment vas-tu ?" in d.text


def test_help_question_with_its_spoken_question_mark():
    d = helped()
    d.feed("Jason comment j'arrête la dictée point d'interrogation", silence(1.5))
    assert [a.item.phrase for a in d.helps] == ["Jason, fin de dictée"] and d.text == ""


def test_help_after_words_of_the_same_pass():
    """The words before the question are typed, the question answered, the dictation goes on
    (the help was lost with them: the dictation ended, 10 December 2026)."""
    d = helped()
    d.feed(
        "je suis content de vous voir", silence(0.35), "Jason comment faire pour effacer un mot", silence(1.5)
    )
    d.feed("merci point", silence(1.5))
    assert [a.item.phrase for a in d.helps] == ["Jason, efface le dernier mot"]
    assert d.text == "Je suis content de vous voir merci. " and d.ends == []


def test_name_after_a_pause_stretched_over_by_whisper():
    """No « point » before the pause, and Whisper starts the name where the word before it
    ends: the pause seen by the earlier pass tells it starts a command (10 December 2026)."""
    d = helped()
    transcribe = d.stream.transcribe

    def glued(audio, prompt):
        found = transcribe(audio, prompt)
        return [(w, found[i - 1][2] if i else s, e) for i, (w, s, e) in enumerate(found)]

    d.stream.transcribe = glued
    d.feed("je suis content de vous voir", silence(1.5), "Jason comment j'efface un mot", silence(1.5))
    assert [a.item.phrase for a in d.helps] == ["Jason, efface le dernier mot"]
    assert "efface" not in d.text and d.ends == []
