"""Spike 4.5 — streaming dictation: text typed while speaking.

A long dictation is replayed as if it came from the microphone (virtual clock: the audio
arrives in real time, each transcription pass takes its real computing time and the next one
waits for it).

The audio buffer is the sentence being said: it starts at the pause before the first word not
typed yet, and each pass transcribes it whole and replaces the pending words (the typed words
it still holds are skipped by aligning the text: Whisper's word times drift). Passes:

- ``seg``: at each pause (0.5 s of silence for streaming Silero);
- ``la<step>``: also every ``step`` seconds while speaking; the pending words two successive
  passes agree on are stable (LocalAgreement-2, as in whisper_streaming, ÚFAL, MIT);
- ``hyb<step>``: as ``la``, but only after 4 s of speech without a pause.

Stable words are *typed* by sentences, as the user chose (6 December 2026): up to the last
sentence end (the real dictation formatter says where: its output ends with . ? ! … or a new
line), confirmed by ``hold`` more words (« à la ligne » then « d'arrivée ») or ``hold_pause``
seconds of silence; with ``--comma-words N``, a sentence of N words or more may also go at a
comma. Each typed piece goes through the same DictationFormatter as successive key-held
dictations (spacing, capitals, « efface le dernier mot »).

Measured per stream: final text vs the expected one and vs a single key-held capture of the
whole stream (same model, beam 5), token error rate (words and punctuation); delay between a
word's end and its typing (mean, 90th percentile), per typed sentence; GPU time per second
of audio.

Sources:
- ``synth``: dictation recordings of tests/corpus/sentences.json put end to end (Silero-trimmed,
  gaps of 0.2 to 2.5 s): a dictée stream per take and an auto stream per take;
- ``corpus``: the recorded long dictations of tests/corpus/stream.json (st-*).

Usage:
    uv run python spikes/bench_stream.py [--sources synth corpus] [--policies seg la1 hyb1]
        [--comma-words 8] [--hold 2] [--hold-pause 1.0] [--out spikes/results/stream.json] [-v]
"""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import re
import statistics
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav  # noqa: E402
from aivoicecontrol.dictation.postprocess import DictationFormatter  # noqa: E402
from aivoicecontrol.dictation.vad import trim_silence  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.turn import SmartTurn, unfinished  # noqa: E402
from aivoicecontrol.wake.vad import FRAME, StreamingVad  # noqa: E402

AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"
VOCABULARY = ["AIVoiceControl"]
FRAME_S = FRAME / SAMPLE_RATE
TICK_S = 0.1
SPEECH_ON, SPEECH_OFF = 0.5, 0.35
SPACES = " \u00a0\u202f"
SYNTH_GAPS = [0.5, 1.2, 0.2, 2.5, 0.8]
SYNTH_DICTEE = [
    "dict-01", "dict-02", "amb-01", "dict-03", "amb-02", "voc-01", "dict-04", "amb-03",
    "hes-01", "dict-05", "amb-04", "voc-03", "list-01", "merci-01", "pause-01", "voc-04",
    "edit-01", "amb-05", "voc-02",
]  # fmt: skip
SYNTH_AUTO = ["auto-01", "auto-02"]
PROMPT_TAIL_CHARS = 200
STYLE_UNTIL_CHARS = 80  # style prompt given until this much text is committed
LONG_S = 20.0  # a buffer this long (Whisper hears 30 s at most): the sentence may go at a comma
FORCE_SEG_S = 25.0  # seg: a buffer this long is transcribed without waiting for a pause


# --- sources ---------------------------------------------------------------------------


@dataclass
class Stream:
    id: str
    mode: str
    audio: np.ndarray
    expected: str


def speech_span(audio: np.ndarray) -> np.ndarray:
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    ts = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=300))
    if not ts:
        return audio[:0]
    start = max(0, ts[0]["start"] - int(0.1 * SAMPLE_RATE))
    end = min(audio.size, ts[-1]["end"] + int(0.2 * SAMPLE_RATE))
    return audio[start:end]


def synth_streams(items: dict) -> list[Stream]:
    streams = []
    for name, ids, mode in (("dictee", SYNTH_DICTEE, "dictee"), ("auto", SYNTH_AUTO, "auto")):
        for take in (1, 2):
            parts, texts = [], []
            for i, item_id in enumerate(ids):
                path = AUDIO_DIR / f"{item_id}_take{take}.wav"
                if not path.exists():
                    continue
                gap = SYNTH_GAPS[(i + take) % len(SYNTH_GAPS)]
                parts += [speech_span(read_wav(path)), np.zeros(int(gap * SAMPLE_RATE), np.float32)]
                texts.append(items[item_id]["expected"])
            if parts:
                audio = np.concatenate([np.zeros(int(0.5 * SAMPLE_RATE), np.float32), *parts])
                streams.append(Stream(f"synth-{name}-t{take}", mode, audio, " ".join(texts)))
    return streams


def corpus_streams() -> list[Stream]:
    corpus = json.loads((ROOT / "tests/corpus/stream.json").read_text())
    streams = []
    for item in corpus["items"]:
        for path in sorted(AUDIO_DIR.glob(f"{item['id']}_take*.wav")):
            take = path.stem.rsplit("_", 1)[1]
            streams.append(Stream(f"{item['id']}-{take}", item["mode"], read_wav(path), item["expected"]))
    return streams


# --- transcription ---------------------------------------------------------------------


@dataclass
class Word:
    text: str
    start: float  # absolute, seconds in the stream
    end: float

    @property
    def key(self) -> str:
        return norm_word(self.text)


def join(words: list[Word]) -> str:
    return "".join(w.text for w in words).strip()


def norm_word(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().replace("’", "'"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\w']", "", text)


class Transcriber:
    def __init__(self, engine: FasterWhisperEngine, beam: int) -> None:
        self.engine = engine
        self.beam = beam

    def words(self, audio: np.ndarray, offset: float, prompt: str | None) -> tuple[list[Word], float]:
        """Words of ``audio`` with absolute times, and the computing time."""
        t = time.perf_counter()
        segments, _ = self.engine._model.transcribe(
            audio,
            language="fr",
            beam_size=self.beam,
            vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=prompt,
            word_timestamps=True,
            # re-decoded hotter only on a repetition loop (« tiret le plan de la ligne » x30),
            # not on a low confidence: a pass must stay short
            temperature=(0.0, 0.4, 0.8),
            log_prob_threshold=None,
        )
        words: list[Word] = []
        for w in (w for seg in segments for w in (seg.words or []) if w.word.strip()):
            if words and not norm_word(w.word):  # « ? » alone (French spacing): part of the word before
                words[-1] = Word(words[-1].text + w.word, words[-1].start, offset + w.end)
            else:
                words.append(Word(w.word, offset + w.start, offset + w.end))
        return drop_loops(words), time.perf_counter() - t


def drop_loops(words: list[Word], max_n: int = 8) -> list[Word]:
    """A run of words repeated three times or more in a row is kept once (Whisper's loops)."""
    keys = [w.key for w in words]
    i = 0
    while i < len(keys):
        for n in range(1, max_n + 1):
            k = 1
            while keys[i + k * n : i + (k + 1) * n] == keys[i : i + n] and len(keys[i : i + n]) == n:
                k += 1
            if k >= 3:
                del words[i + n : i + k * n], keys[i + n : i + k * n]
                break
        i += 1
    return words


# --- typing by sentences ---------------------------------------------------------------


@dataclass
class Typed:
    raw: str
    at: float  # stream time when typed
    words: list[Word]


def clone(fmt: DictationFormatter) -> DictationFormatter:
    """A copy whose use leaves ``fmt`` untouched (its state: context, history, mode)."""
    probe = copy.copy(fmt)
    probe._history = list(fmt._history)
    return probe


class Typist:
    """Pending words → typed sentences (held until confirmed), through the dictation formatter.

    ``pending`` (the words heard since the last typed one) is replaced at each pass; only its
    first ``stable`` words may be typed (all of them after a pass at a pause)."""

    def __init__(self, mode: str, hold: int, hold_pause: float, comma_words: int = 0) -> None:
        self.comma_words = comma_words  # a sentence this long may be typed up to a comma (0: never)
        self.long = False  # the sentence fills the buffer: typed up to a comma whatever its length
        self.formatter = DictationFormatter("fr", mode, VOCABULARY, clock=lambda: 0.0)
        self.hold = hold
        self.hold_pause = hold_pause
        self.pending: list[Word] = []
        self.stable = 0
        self.typed: list[Word] = []
        self.out: list[Typed] = []
        self.buffer = ""
        self.version = 0  # bumped when ``pending`` changes
        self._checked: tuple | None = None

    def set_pending(self, words: list[Word], stable: int) -> None:
        self.pending, self.stable = words, stable
        self.version += 1

    def _type(self, n: int, at: float) -> int:
        words = self.pending[:n]
        raw = join(words)
        edit = self.formatter.format(raw)
        if edit.backspaces:
            self.buffer = self.buffer[: max(0, len(self.buffer) - edit.backspaces)]
        self.buffer += edit.text
        self.out.append(Typed(raw, at, words))
        self.typed += words
        self.pending, self.stable = self.pending[n:], max(0, self.stable - n)
        self.version += 1
        return n

    def _formatted(self, n: int) -> str:
        return clone(self.formatter).format(join(self.pending[:n])).text

    def update(self, at: float, silence: float, final: bool = False) -> int:
        """Type what can be; the number of words typed."""
        if not self.pending:
            return 0
        if final:
            return self._type(len(self.pending), at)
        state = (self.version, silence >= self.hold_pause)
        if state == self._checked:
            return 0
        self._checked = state
        whole = self._formatted(self.stable)
        # the last sentence end with enough stable words after it (or a long enough silence)
        for n in range(self.stable, 0, -1):
            after = self.stable - n
            if (after == 0 or after < self.hold) and silence < self.hold_pause:
                continue
            text = self._formatted(n).rstrip(SPACES)
            ends = bool(text) and (
                text[-1] in ".?!…\n" or (text[-1] == "»" and text[-3:-1].strip(SPACES)[-1:] in ".?!…")
            )
            long = self.long or (self.comma_words and n >= self.comma_words)
            if long and text.endswith((",", ";", ":")):
                ends = True
            if ends and (after == 0 or whole.startswith(text)):
                return self._type(n, at)
        return 0


# --- streaming simulation --------------------------------------------------------------


@dataclass
class Result:
    typed: list[Typed] = field(default_factory=list)
    text: str = ""
    passes: int = 0
    gpu_s: float = 0.0
    pass_s: list[float] = field(default_factory=list)


class Simulation:
    """The audio buffer holds the sentence being said: it starts at the pause before the
    first word not yet typed. Each pass transcribes it whole (the typed words it still holds
    are skipped by aligning the text) and replaces the pending words."""

    def __init__(self, stream: Stream, stt: Transcriber, policy: str, args) -> None:
        self.s = stream
        self.stt = stt
        self.policy = policy
        self.step = float(policy.lstrip("lahyb")) if policy != "seg" else None
        self.min_run = args.hyb_min if policy.startswith("hyb") else 0.0
        self.turn = SmartTurn() if args.turn else None
        self.rules = get_rules("fr")
        self.args = args
        self.typist = Typist(
            stream.mode, args.hold if stream.mode == "dictee" else 0, args.hold_pause, args.comma_words
        )
        self.style_prompt = DictationFormatter("fr", stream.mode, VOCABULARY).prompt
        vad = StreamingVad()  # frame by frame, causal: the same values as live
        n = stream.audio.size // FRAME
        probs = vad(stream.audio[: n * FRAME]) if n else np.zeros(0)
        self.speech = self._hysteresis(probs)
        self.result = Result()
        self.buf_start = 0.0
        self.buf_typed = 0  # index in typist.typed of the first typed word in the buffer
        self.pauses: list[tuple[float, int]] = []  # (pause time, words heard before it)
        self.seg_start = 0.0  # end of the last pause
        self.prev: list[str] = []  # previous sliding pass: pending keys, for the agreement
        self.last_pass = -1.0
        self.judged: list[tuple[float, float, int]] = []

    @staticmethod
    def _hysteresis(probs: np.ndarray) -> np.ndarray:
        out = np.zeros(probs.size, bool)
        on = False
        for i, p in enumerate(probs):
            on = p >= (SPEECH_OFF if on else SPEECH_ON)
            out[i] = on
        return out

    def last_speech_end(self, t: float) -> float | None:
        i = min(int(t / FRAME_S), self.speech.size)
        idx = np.flatnonzero(self.speech[:i])
        return None if not idx.size else (idx[-1] + 1) * FRAME_S

    def prompt(self) -> str | None:
        # only text before the buffer: Whisper given the words it is about to hear skips them
        tail = join(self.typist.typed[: self.buf_typed])
        if len(tail) > PROMPT_TAIL_CHARS:
            tail = tail[-PROMPT_TAIL_CHARS:]
            tail = tail[tail.find(" ") + 1 :]
        if len(tail) >= STYLE_UNTIL_CHARS:  # the text dictated shows the style: Whisper copied the
            return tail  # style prompt's own words (« tiret le budget point à la ligne ») into a pass
        return " ".join(p for p in (self.style_prompt, tail) if p) or None

    def run_pass(self, t: float, upto: float) -> list[Word] | None:
        """The pending words heard in the buffer, or None if it is too short."""
        a, b = int(self.buf_start * SAMPLE_RATE), int(upto * SAMPLE_RATE)
        if b - a < int(0.3 * SAMPLE_RATE):
            return None
        words, cost = self.stt.words(self.s.audio[a:b], self.buf_start, self.prompt())
        self.result.passes += 1
        self.result.gpu_s += cost
        self.result.pass_s.append(cost)
        self.last_pass = t
        self.busy = t + cost
        return words[self._skip_typed(words) :]

    def _skip_typed(self, words: list[Word]) -> int:
        """Index of the first word of ``words`` not typed yet: the typed words still in the
        buffer start it; aligned on the text (Whisper's word times drift)."""
        done = [w.key for w in self.typist.typed[self.buf_typed :]]
        if not done:
            return 0
        keys = [w.key for w in words][: len(done) + 3]
        blocks = [
            b
            for b in difflib.SequenceMatcher(None, done, keys, autojunk=False).get_matching_blocks()
            if b.size
        ]
        if not blocks:
            return min(len(words), len(done))
        last = blocks[-1]
        return min(len(words), last.b + last.size + (len(done) - last.a - last.size))

    def agree(self, words: list[Word]) -> int:
        strict = self.s.mode == "auto"  # Whisper's punctuation is kept: it must agree too
        keys = [w.text.strip().lower() if strict else w.key for w in words]
        n = 0
        for a, b in zip(self.prev, keys, strict=False):
            if a != b:
                break
            n += 1
        self.prev = keys
        return n

    def judge(self, speech_end: float, words: list[Word]) -> float:
        """Silence confirming a sentence end at this pause (the end-of-request judge, wake/turn.py):
        intonation (Smart Turn, on the sentence up to 0.2 s after the speech) and text."""
        a, b = int(self.buf_start * SAMPLE_RATE), int((speech_end + 0.2) * SAMPLE_RATE)
        prob = self.turn(self.s.audio[a:b])
        doubts = int(prob < 0.5) + int(unfinished(join(words), self.rules))
        self.judged.append((round(speech_end, 1), round(prob, 2), doubts))
        return (self.args.hold_pause, self.args.hold_doubt, self.args.hold_unfinished)[doubts]

    def move_buffer(self) -> None:
        """Start the buffer at the last pause before which every word is typed."""
        typed = len(self.typist.typed)
        while self.pauses and self.pauses[0][1] <= typed:
            self.buf_start, self.buf_typed = self.pauses.pop(0)

    def run(self) -> Result:
        end_t = self.s.audio.size / SAMPLE_RATE
        t, self.busy = 0.0, 0.0
        finalized = -1.0  # speech end already transcribed at a pause
        while True:
            t = round(t + TICK_S, 6)
            if t < self.busy:
                continue
            avail = min(t, end_t)
            speech_end = self.last_speech_end(avail)
            silence = avail - speech_end if speech_end is not None else avail
            done = t >= end_t + 0.5
            heard_new = speech_end is not None and speech_end > max(self.seg_start, finalized)
            forced = self.policy == "seg" and heard_new and avail - self.buf_start > FORCE_SEG_S
            if done or forced or (silence >= self.args.pause and heard_new):
                if heard_new and (words := self.run_pass(t, avail)) is not None:
                    self.typist.set_pending(words, len(words))  # at a pause: all stable
                    if self.turn is not None and speech_end is not None:
                        self.typist.hold_pause = self.judge(speech_end, words)
                    self.pauses.append((avail, len(self.typist.typed) + len(words)))
                finalized, self.seg_start, self.prev = (speech_end or 0.0), avail, []
                if done:
                    self.typist.update(max(self.busy, t), silence, final=True)
                    break
            elif (
                self.step
                and heard_new
                and t - self.last_pass >= self.step
                and silence < self.args.pause
                and avail - self.seg_start >= self.min_run
                and (words := self.run_pass(t, avail)) is not None
            ):
                self.typist.set_pending(words, self.agree(words))
            self.typist.long = avail - self.buf_start > LONG_S
            if typed := self.typist.update(max(self.busy, t), silence):
                self.prev = self.prev[typed:]
                self.move_buffer()
        self.result.typed = self.typist.out
        self.result.text = self.typist.buffer
        return self.result


# --- scoring ---------------------------------------------------------------------------


def tokens(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("\u00a0", " ").replace("\u202f", " ")
    return re.findall(r"[\w'-]+|[.,;:!?…«»()\n]", unicodedata.normalize("NFC", text))


def ter(ref: str, hyp: str) -> float:
    """Token error rate (words and punctuation): Levenshtein distance over tokens."""
    r, h = tokens(ref), tokens(hyp)
    if not r:
        return float(bool(h))
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / len(r)


def delays(result: Result) -> tuple[list[float], list[float]]:
    word_d = [p.at - w.end for p in result.typed for w in p.words]
    sent_d = [p.at - p.words[-1].end for p in result.typed if p.words]
    return word_d, sent_d


def batch(stream: Stream, engine: FasterWhisperEngine) -> tuple[str, float]:
    """What a single key-held capture of the whole stream gives."""
    fmt = DictationFormatter("fr", stream.mode, VOCABULARY, clock=lambda: 0.0)
    t = time.perf_counter()
    raw = engine.transcribe(trim_silence(stream.audio), prompt=fmt.prompt)
    cost = time.perf_counter() - t
    return fmt.format(raw).text, cost


def pct(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--sources", nargs="+", default=["synth", "corpus"])
    parser.add_argument("--policies", nargs="+", default=["seg", "la1", "hyb1"])
    parser.add_argument("--model", default="large-v3-turbo")
    parser.add_argument("--beam", type=int, default=1, help="beam of the streaming passes")
    parser.add_argument("--hold", type=int, default=2, help="words confirming a sentence end")
    parser.add_argument("--hold-pause", type=float, default=1.0, help="or this much silence")
    parser.add_argument("--comma-words", type=int, default=0, help="type a sentence this long at commas")
    parser.add_argument(
        "--hyb-min", type=float, default=4.0, help="hyb: sliding passes after this much speech"
    )
    parser.add_argument(
        "--turn", action="store_true", help="silence confirming a sentence end set by the judge"
    )
    parser.add_argument("--hold-doubt", type=float, default=2.5, help="--turn: silence when one cue doubts")
    parser.add_argument("--hold-unfinished", type=float, default=5.0, help="--turn: when both doubt")
    parser.add_argument("--pause", type=float, default=0.5, help="silence ending a segment")
    parser.add_argument("--only", nargs="*", help="stream id prefixes")
    parser.add_argument("--out", type=Path)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    items = {it["id"]: it for it in json.loads((ROOT / "tests/corpus/sentences.json").read_text())["items"]}
    streams = []
    if "synth" in args.sources:
        streams += synth_streams(items)
    if "corpus" in args.sources:
        streams += corpus_streams()
    if args.only:
        streams = [s for s in streams if any(s.id.startswith(p) for p in args.only)]

    engine = FasterWhisperEngine(args.model, beam_size=5)
    engine.load()
    engine.transcribe(np.zeros(SAMPLE_RATE, np.float32))  # warm-up
    stt = Transcriber(engine, args.beam)

    report = {"args": {k: str(v) for k, v in vars(args).items()}, "streams": {}}
    summary: dict[str, dict[str, list[float]]] = {}
    for stream in streams:
        dur = stream.audio.size / SAMPLE_RATE
        ref_text, ref_cost = batch(stream, engine)
        print(f"\n=== {stream.id} ({stream.mode}, {dur:.0f} s) ===")
        print(f"  batch : TER/exp {ter(stream.expected, ref_text):.3f}  ({ref_cost:.2f} s de calcul)")
        if args.verbose:
            print(f"    {ref_text!r}")
        entry = {
            "duration_s": dur,
            "batch": {"text": ref_text, "ter_expected": ter(stream.expected, ref_text)},
        }
        for policy in args.policies:
            res_sim = Simulation(stream, stt, policy, args)
            res = res_sim.run()
            wd, sd = delays(res)
            row = {
                "ter_expected": ter(stream.expected, res.text),
                "ter_batch": ter(ref_text, res.text),
                "word_delay_mean": statistics.fmean(wd) if wd else float("nan"),
                "word_delay_p90": pct(wd, 90),
                "sentence_delay_mean": statistics.fmean(sd) if sd else float("nan"),
                "sentence_delay_max": max(sd) if sd else float("nan"),
                "gpu_per_audio_s": res.gpu_s / dur,
                "passes": res.passes,
                "pass_mean_s": statistics.fmean(res.pass_s) if res.pass_s else 0.0,
                "pass_max_s": max(res.pass_s, default=0.0),
                "pieces": len(res.typed),
            }
            entry[policy] = {**row, "text": res.text, "typed": [(round(p.at, 2), p.raw) for p in res.typed]}
            for k, v in row.items():
                summary.setdefault(policy, {}).setdefault(k, []).append(v)
            print(
                f"  {policy:6}: TER/exp {row['ter_expected']:.3f}  TER/batch {row['ter_batch']:.3f}  "
                f"mot {row['word_delay_mean']:.1f} s (p90 {row['word_delay_p90']:.1f})  "
                f"phrase {row['sentence_delay_mean']:.1f} s (max {row['sentence_delay_max']:.1f})  "
                f"GPU {100 * row['gpu_per_audio_s']:.0f} %  {res.passes} passes "
                f"({row['pass_mean_s']:.2f} s, max {row['pass_max_s']:.2f}), {len(res.typed)} morceaux"
            )
            if args.verbose:
                if res_sim.judged:
                    print("      pauses (fin, Smart Turn, doutes) :", res_sim.judged)
                for p in res.typed:
                    print(f"      {p.at:6.1f}  {p.raw}")
                print(f"    {res.text!r}")
        report["streams"][stream.id] = entry

    print("\n=== moyenne ===")
    for policy, rows in summary.items():
        m = {k: statistics.fmean(v) for k, v in rows.items()}
        print(
            f"  {policy:6}: TER/exp {m['ter_expected']:.3f}  TER/batch {m['ter_batch']:.3f}  "
            f"mot {m['word_delay_mean']:.1f} s (p90 {m['word_delay_p90']:.1f})  "
            f"phrase {m['sentence_delay_mean']:.1f} s  GPU {100 * m['gpu_per_audio_s']:.0f} %"
        )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
