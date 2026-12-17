"""English sentences spoken by English synthetic voices, to drive the assistant in English.

The sentences are in tests/corpus/en/commands.json (what to play, how, and what should happen);
the clips go to tests/corpus/en/audio/<voice>/<id>.wav (16 kHz mono, not kept by git).

    uv run python scripts/corpus_en.py make                 # every clip, voices cosette and javert
    uv run python scripts/corpus_en.py make --name Jarvis --voices alba
    uv run python scripts/corpus_en.py check                # Whisper (English) on each clip
    uv run python scripts/corpus_en.py play                 # one by one, Enter to play
    uv run python scripts/corpus_en.py play h01 h03 --voice javert

The voices are those of Pocket TTS (local, the « tts » option); the assistant's name is the
configured one unless --name is given. Hands-free with the name recorded in your own voice
(« Record my voice »), a synthetic voice saying the name may not wake the assistant: for these
trials, write « voice = false » in the [wake] section of config.toml (the name is then found by
transcription), or hold the command key while a clip plays.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import threading
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus" / "en" / "commands.json"
AUDIO = ROOT / "tests" / "corpus" / "en" / "audio"
RATE = 16000
LEAD_S, TAIL_S = 3.0, 1.0  # silence around each sentence
HOW = {
    "dictation_key": "tenir la touche de dictée pendant la lecture",
    "command_key": "tenir la touche des commandes pendant la lecture",
    "hands_free": "mains libres activé",
    "answer": "juste après une question de l'assistant",
    "follow_up": "dans les 6 s après la réponse précédente, sans le prénom",
}


def load_items(ids: list[str]) -> list[dict]:
    items = json.loads(CORPUS.read_text(encoding="utf-8"))["items"]
    return [i for i in items if not ids or i["id"] in ids]


def assistant_name() -> str:
    from aivoicecontrol.config import load_config

    name = load_config().wake.name
    return name if name != name.lower() else name.title()  # « jarvis » in the settings


def said(item: dict, name: str) -> str:
    return item["text"].replace("{name}", name)


def write_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def make(args: argparse.Namespace) -> int:
    from aivoicecontrol.audio.wav import resample
    from aivoicecontrol.tts.pocket import PocketEngine

    name = args.name or assistant_name()
    items = load_items(args.ids)
    for voice in args.voices.split(","):
        engine = PocketEngine(voice=voice, language="en")
        engine.load()
        for item in items:
            text = said(item, name)
            chunks = list(engine.stream(text, threading.Event()))
            audio = resample(np.concatenate(chunks).astype(np.float32), engine.sample_rate, RATE)
            peak = float(np.max(np.abs(audio))) or 1.0
            audio = audio / peak * 0.8
            silence = lambda s: np.zeros(int(s * RATE), np.float32)  # noqa: E731
            path = AUDIO / voice / f"{item['id']}.wav"
            write_wav(path, np.concatenate([silence(LEAD_S), audio, silence(TAIL_S)]))
            print(f"{voice}/{item['id']}.wav\t{text}")
    (AUDIO / ".gitignore").write_text("*\n", encoding="utf-8")
    return 0


def check(args: argparse.Namespace) -> int:
    """What Whisper hears in each clip, as the assistant would (English, its formatting)."""
    from aivoicecontrol.audio import read_wav
    from aivoicecontrol.config import Config
    from aivoicecontrol.dictation.service import make_formatter
    from aivoicecontrol.dictation.vad import trim_silence
    from aivoicecontrol.stt import create_engine

    config = Config()
    config.language = "en"
    engine = create_engine(config)
    engine.load()
    for item in load_items(args.ids):
        path = AUDIO / args.voice / f"{item['id']}.wav"
        if not path.exists():
            print(f"{item['id']}\t(missing: make first)")
            continue
        formatter = make_formatter(config)
        dictation = item["mode"] == "dictation_key"
        prompt = formatter.prompt if dictation else formatter.command_prompt
        text = engine.transcribe(trim_silence(read_wav(path)), prompt=prompt or None)
        if dictation:
            edit = formatter.format(text)
            shown = (
                repr(edit.text.rstrip()) if edit.text.strip() else f"[{edit.message or 'rien'}] ({text!r})"
            )
        else:
            shown = repr(text)
        print(f"{item['id']}\t{shown}")
    return 0


def play(args: argparse.Namespace) -> int:
    player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
    if player is None:
        sys.exit("Aucun lecteur trouvé (pw-play, paplay ou aplay).")
    name = args.name or assistant_name()
    for item in load_items(args.ids):
        path = AUDIO / args.voice / f"{item['id']}.wav"
        print(f"\n[{item['id']}] {HOW[item['mode']]}")
        print(f"   « {said(item, name)} »")
        print(f"   attendu : {item['expect'].replace('{name}', name)}")
        while True:
            answer = input("   Entrée : jouer · s : passer · q : quitter > ").strip().lower()
            if answer == "q":
                return 0
            if answer == "s":
                break
            if not path.exists():
                print("   (clip absent : lancer « make » d'abord)")
                break
            time.sleep(3)
            subprocess.run([player, str(path)], check=False)
            if input("   r : rejouer, Entrée : suivante > ").strip().lower() != "r":
                break
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("make", help="synthesize the clips")
    p.add_argument("ids", nargs="*")
    p.add_argument("--voices", default="cosette,javert", help="Pocket TTS voices, comma-separated")
    p.add_argument("--name", help="the assistant's name (default: the configured one)")
    p.set_defaults(func=make)
    p = sub.add_parser("check", help="transcribe the clips with Whisper in English")
    p.add_argument("ids", nargs="*")
    p.add_argument("--voice", default="cosette")
    p.set_defaults(func=check)
    p = sub.add_parser("play", help="play the clips one by one, with what should happen")
    p.add_argument("ids", nargs="*")
    p.add_argument("--voice", default="cosette")
    p.add_argument("--name", help="the assistant's name said in the clips (default: the configured one)")
    p.set_defaults(func=play)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
