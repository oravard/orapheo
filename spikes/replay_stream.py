"""Replay of the recorded long dictations (tests/corpus/stream.json) through the real streaming
dictation (dictation/stream.py): streaming Silero, Whisper turbo on this computer, the dictation
formatter; only the typing is simulated (a text buffer). Shows what is typed, when, and how
the dictation ends.

Usage:
    uv run python spikes/replay_stream.py [--only st-cmd ...] [--model large-v3-turbo]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav  # noqa: E402
from aivoicecontrol.dictation.postprocess import DictationFormatter  # noqa: E402
from aivoicecontrol.dictation.stream import DictationEnd, StreamingDictation  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.vad import FRAME, StreamingVad  # noqa: E402

AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def type_text(self, text: str) -> None:
        self.text += text

    def delete_backward(self, count: int) -> None:
        self.text = self.text[: len(self.text) - count]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--model", default="large-v3-turbo")
    args = parser.parse_args()
    engine = FasterWhisperEngine(args.model)
    engine.load()
    engine.stream_words(np.zeros(SAMPLE_RATE, np.float32))
    corpus = json.loads((ROOT / "tests/corpus/stream.json").read_text())
    for item in corpus["items"]:
        if args.only and not any(item["id"].startswith(p) for p in args.only):
            continue
        for path in sorted(AUDIO_DIR.glob(f"{item['id']}_take*.wav")):
            audio = np.concatenate([read_wav(path), np.zeros(3 * SAMPLE_RATE, np.float32)])
            screen, ends, log = Screen(), [], []
            clock = {"t": 0.0}
            stream = StreamingDictation(
                engine.stream_words,
                DictationFormatter("fr", item["mode"], ["AIVoiceControl"]),
                screen,
                get_rules("fr"),
                "Jason",
                on_typed=lambda piece, log=log, clock=clock: log.append((clock["t"], piece)),
                on_end=ends.append,
            )
            vad = StreamingVad()
            n = len(audio) // FRAME
            frames = audio[: n * FRAME].reshape(-1, FRAME)
            probs = vad(frames)
            t0 = time.perf_counter()
            for i, (frame, prob) in enumerate(zip(frames, probs, strict=True)):
                clock["t"] = (i + 1) * FRAME / SAMPLE_RATE
                stream.feed(frame, float(prob))
                if stream.done:
                    break
            if not stream.done:
                stream.finish(DictationEnd.STOPPED)
            spent = time.perf_counter() - t0
            print(f"\n=== {path.stem} ({len(audio) / SAMPLE_RATE:.0f} s, calcul {spent:.1f} s) ===")
            for t, piece in log:
                erased = f" ⌫{piece.backspaces}" if piece.backspaces else ""
                print(
                    f"  {t:5.1f}{erased}  {piece.text!r}" + (f"  [{piece.message}]" if piece.message else "")
                )
            print(f"  fin : {ends[0].value if ends else '?'}")
            print(f"  texte : {screen.text!r}")
            print(f"  attendu : {item['expected']!r}")


if __name__ == "__main__":
    main()
