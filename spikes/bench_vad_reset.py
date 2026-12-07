"""Silero's state forgotten after a stretch without speech (wake/vad.py): its effect on dictation.

Through long stretches without speech, the state of the streaming Silero drifts and it stops
hearing speech (after 20 s of the room's noise, 0.02 for a voice it scores 0.9 when fresh).
Here every recording of the dictation corpora (sentences, stream, late) and the silences is
transcribed as the key-held dictation does it (dictation/vad.py ``trim_silence``, with the
level rule, then Whisper turbo and the formatter), for each delay before the state is
forgotten (0: never, as before), and replayed through the streaming dictation
(dictation/stream.py) for the « stream » and « late » corpora. Only the differences between
the variants are shown, with the expected text; then the takes equal to the expected text.

Usage:
    uv run python spikes/bench_vad_reset.py [--resets 0 1 2] [--corpus sentences late stream]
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
from aivoicecontrol.wake.vad import FRAME, StreamingVad  # noqa: E402

AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def type_text(self, text: str) -> None:
        self.text += text

    def delete_backward(self, count: int) -> None:
        self.text = self.text[: len(self.text) - count]


def key_mode(engine, audio, mode: str, reset: float) -> str:
    fmt = DictationFormatter("fr", mode)
    speech = trim_silence(audio, reset_after_s=reset)
    if speech.size < 0.3 * SAMPLE_RATE:
        return ""
    return fmt.format(engine.transcribe(speech, prompt=fmt.prompt)).text


def stream_mode(engine, audio, mode: str, reset: float) -> str:
    screen = Screen()
    stream = StreamingDictation(
        engine.stream_words, DictationFormatter("fr", mode), screen, get_rules("fr"), "Jason"
    )
    audio = np.concatenate([audio, np.zeros(SAMPLE_RATE, np.float32)])  # then a key tap
    frames = audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME)
    for frame, prob in zip(frames, StreamingVad(reset)(frames), strict=True):
        stream.feed(frame, float(prob))
        if stream.done:
            break
    stream.finish(DictationEnd.KEY)
    return screen.text


def norm(text: str) -> str:
    return text.replace(" ", " ").replace(" ", " ").replace("’", "'").strip()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--resets", type=float, nargs="*", default=[0.0, 1.0, 2.0])
    parser.add_argument("--corpus", nargs="*", default=["sentences", "late", "stream"])
    args = parser.parse_args()
    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    takes = []  # (corpus, path, mode, expected)
    for name in args.corpus:
        for item in json.loads((ROOT / f"tests/corpus/{name}.json").read_text())["items"]:
            for path in sorted(AUDIO_DIR.glob(f"{item['id']}_take*.wav")):
                takes.append((name, path, item.get("mode", "dictee"), item.get("expected")))
    if "sentences" in args.corpus:  # the silences and noises of the main corpus
        noises = ("sil-*", "silence-*", "noise-*", "*-silence")
        for path in sorted(p for g in noises for p in AUDIO_DIR.glob(f"{g}_take*.wav")):
            if not any(p == path for _, p, _, _ in takes):
                takes.append(("sentences", path, "dictee", None))
    runs = [("key", key_mode), ("stream", stream_mode)]
    score: dict[tuple[str, str, float], list[int]] = {}
    for corpus, path, mode, expected in takes:
        audio = read_wav(path)
        if len(audio) < 2 * SAMPLE_RATE and corpus == "late":
            continue
        for kind, run in runs:
            if kind == "stream" and corpus == "sentences":
                continue
            got = {r: norm(run(engine, audio, mode, r)) for r in args.resets}
            for r, text in got.items():
                s = score.setdefault((corpus, kind, r), [0, 0])
                s[0] += expected is not None and text == norm(expected)
                s[1] += expected is not None
            if len(set(got.values())) > 1:
                print(f"\n{path.stem} [{kind}]  attendu : {norm(expected) if expected else '—'!r}")
                for r, text in got.items():
                    print(f"  remise {r:g} s : {text!r}")
            elif expected is None and next(iter(got.values())):
                print(f"\n{path.stem} [{kind}]  (bruit) texte inventé : {next(iter(got.values()))!r}")
    print("\nPrises identiques au texte attendu :")
    for (corpus, kind, r), (ok, total) in score.items():
        if total:
            print(f"  {corpus:9s} {kind:6s} remise {r:g} s : {ok}/{total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
