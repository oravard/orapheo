"""Punctuation said after a reflection pause (tests/corpus/late.json): « point » or « à la ligne »
alone, seconds after the sentence, which Silero no longer takes for speech.

Each take is replayed in both modes, with the real Silero and Whisper turbo:

- **key**: the whole capture, silences trimmed by Silero (dictation/vad.py), transcribed once;
- **stream**: the streaming dictation (dictation/stream.py), frame by frame, then ended by a
  key one second after the take (the user taps to stop).

Variants: ``dérive`` (Silero's state never forgotten, as before), ``remise`` (as shipped:
forgotten after 2 s without speech, wake/vad.py). Silero's state drifts through the pause: the
lone word scored 0.1 to 0.4. Tried before finding the drift: a frame clearly above the room's
level (6 dB above the 10th percentile of the last 10 s) for 2 frames in a row, where Silero
hears a little voice (0.1), counted as speech too: key 10 → 14/15, stream 12 → 14/15, but with
the state forgotten it added nothing and typed a noise (« Bonjour »); dropped. (Transcribing once
more at the dictation's end whatever followed the last pass was tried too: Whisper wrote a word
on the trailing silence, « On », « Et », « Bonjour », in 12 takes out of 15.)

Usage:
    uv run python spikes/bench_late.py [--only late-point ...] [--verbose]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav  # noqa: E402
from aivoicecontrol.dictation.postprocess import DictationFormatter  # noqa: E402
from aivoicecontrol.dictation.stream import DictationEnd, StreamingDictation  # noqa: E402
from aivoicecontrol.dictation.vad import trim_silence  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.vad import FRAME, RESET_AFTER_S, StreamingVad  # noqa: E402

AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"
FRAME_S = FRAME / SAMPLE_RATE


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def type_text(self, text: str) -> None:
        self.text += text

    def delete_backward(self, count: int) -> None:
        self.text = self.text[: len(self.text) - count]


def key_mode(engine, audio, reset: float) -> str:
    fmt = DictationFormatter("fr", "dictee")
    speech = trim_silence(audio, reset_after_s=reset)
    if speech.size < 0.3 * SAMPLE_RATE:
        return ""
    return fmt.format(engine.transcribe(speech, prompt=fmt.prompt)).text


def stream_mode(engine, audio, reset: float) -> str:
    screen = Screen()
    stream = StreamingDictation(
        engine.stream_words,
        DictationFormatter("fr", "dictee"),
        screen,
        get_rules("fr"),
        "Jason",
    )
    audio = np.concatenate([audio, np.zeros(SAMPLE_RATE, np.float32)])  # then a tap
    n = len(audio) // FRAME
    frames = audio[: n * FRAME].reshape(-1, FRAME)
    for frame, prob in zip(frames, StreamingVad(reset)(frames), strict=True):
        stream.feed(frame, float(prob))
        if stream.done:
            break
    stream.finish(DictationEnd.KEY)
    return screen.text


def norm(text: str) -> str:
    return text.replace(" ", " ").replace(" ", " ").replace("’", "'").strip()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    names, rules = ["dérive", "remise"], [0.0, RESET_AFTER_S]
    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    corpus = json.loads((ROOT / "tests/corpus/late.json").read_text())
    score = {(m, nm): [0, 0] for m in ("key", "stream") for nm in names}
    for item in corpus["items"]:
        if args.only and not any(item["id"].startswith(p) for p in args.only):
            continue
        for path in sorted(AUDIO_DIR.glob(f"{item['id']}_take*.wav")):
            audio = read_wav(path)
            if len(audio) < 2 * SAMPLE_RATE:
                print(f"\n{path.stem}: prise trop courte, ignorée")
                continue
            expected = norm(item["expected"])
            print(f"\n=== {path.stem} ({len(audio) / SAMPLE_RATE:.1f} s) attendu : {expected!r}")
            for mode, run in (("key", key_mode), ("stream", stream_mode)):
                for nm, rule in zip(names, rules, strict=True):
                    got = norm(run(engine, audio, rule))
                    ok = got == expected
                    score[(mode, nm)][0] += ok
                    score[(mode, nm)][1] += 1
                    if args.verbose or not ok:
                        print(f"  {mode:6} {nm:10} {'ok' if ok else '✗ '} {got!r}")
                    else:
                        print(f"  {mode:6} {nm:10} ok")
    print("\nRésultats (texte identique à l'attendu) :")
    for (mode, nm), (ok, total) in score.items():
        print(f"  {mode:6} {nm:10} {ok}/{total}")


if __name__ == "__main__":
    main()
