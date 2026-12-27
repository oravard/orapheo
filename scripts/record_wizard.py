"""Record the sentences the guide says before the computer's voice is there
(src/orapheo/wizard/sounds, Opus files and their index).

    uv run python scripts/record_wizard.py          # the sentences new or changed
    uv run python scripts/record_wizard.py --all    # every sentence again
    uv run python scripts/record_wizard.py --again fr/waiting   # one of them

A sentence is never read twice the same way: up to three takes are made, and the one Whisper
(« small », on the processor) understands best is kept.

The voices are those of ``wizard/texts.py`` (VOICES), read by Pocket TTS on this computer. Check
the translations first (scripts/i18n.py): the English sentences come from them.
"""

from __future__ import annotations

import argparse
import difflib
import functools
import json
import re
import sys
import threading
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from orapheo.translations import set_language, tr
from orapheo.tts.pocket import PocketEngine
from orapheo.wizard.texts import RECORDED, VOICES, spoken
from orapheo.wizard.voice import SOUNDS

BIT_RATE = 48_000
SILENCE = 1e-3
TAKES = 3
UNDERSTOOD = 0.97  # as good as said: no other take


def write_opus(path: Path, audio: np.ndarray, rate: int) -> None:
    import av

    with av.open(str(path), "w", format="ogg") as file:
        stream = file.add_stream("libopus", rate=48_000, layout="mono")
        stream.bit_rate = BIT_RATE
        frame = av.AudioFrame.from_ndarray(audio[None, :].astype(np.float32), format="flt", layout="mono")
        frame.sample_rate = rate
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            file.mux(packet)


def words(text: str) -> list[str]:
    return re.sub(r"[^\w ]", " ", text.lower().replace("orapheo", "").replace("’", " ")).split()


@functools.cache
def whisper():
    from faster_whisper import WhisperModel

    return WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)


def understood(audio: np.ndarray, rate: int, text: str, language: str) -> float:
    """How much of ``text`` is recognized in ``audio``, 0 to 1."""
    from orapheo.audio.wav import SAMPLE_RATE, resample

    segments, _ = whisper().transcribe(resample(audio, rate, SAMPLE_RATE), language=language)
    heard = " ".join(s.text for s in segments)
    return difflib.SequenceMatcher(None, words(text), words(heard)).ratio()


def take(engine, said: str) -> np.ndarray:
    audio = np.concatenate(list(engine.stream(said, threading.Event())))
    loud = np.flatnonzero(np.abs(audio) >= SILENCE)
    return audio[max(0, loud[0] - 480) : loud[-1] + 1200]  # silences around left out


def best_take(engine, said: str, language: str) -> tuple[np.ndarray, float]:
    best, score = np.zeros(0, dtype=np.float32), -1.0
    for _ in range(TAKES):
        audio = take(engine, said)
        if (found := understood(audio, engine.sample_rate, said, language)) > score:
            best, score = audio, found
        if score >= UNDERSTOOD:
            break
    return best, score


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--all", action="store_true", help="record every sentence again")
    parser.add_argument("--language", choices=sorted(VOICES), help="this language only")
    parser.add_argument("--again", nargs="+", default=[], metavar="LANGUAGE/NAME")
    args = parser.parse_args()
    for language, voice in VOICES.items():
        if args.language not in (None, language):
            continue
        set_language(language)
        folder = SOUNDS / language
        folder.mkdir(parents=True, exist_ok=True)
        index_path = folder / "index.json"
        old = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
        wanted = {key: tr(text) for key, text in RECORDED.items()}
        if language != "fr" and (same := [k for k, t in wanted.items() if t == RECORDED[k]]):
            sys.exit(f"{language}: not translated yet: {', '.join(same)}")
        engine = None
        for key, text in wanted.items():
            path = folder / f"{key}.opus"
            if (
                not args.all
                and f"{language}/{key}" not in args.again
                and old.get(key) == text
                and path.exists()
            ):
                continue
            if engine is None:
                engine = PocketEngine(voice=voice, language=language)
                engine.load()
            said = spoken(text)
            if language == "fr":
                from orapheo.tts.fr import speakable

                said = speakable(said)
            audio, score = best_take(engine, said, language)
            write_opus(path, audio, engine.sample_rate)
            print(
                f"{language}/{path.name}: {len(audio) / engine.sample_rate:.1f} s, "
                f"understood {score:.0%}: {said}"
            )
        index_path.write_text(json.dumps(wanted, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        for path in folder.glob("*.opus"):
            if path.stem not in wanted:
                path.unlink()
                print(f"{language}/{path.name}: no longer said, removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
