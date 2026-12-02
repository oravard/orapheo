"""Command-line entry point: ``aivc`` (or ``python -m aivoicecontrol``).

Command-line front-end until the tray application (step 2.4).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from pathlib import Path

from aivoicecontrol import __version__
from aivoicecontrol.config import Config, load_config


def wait_for_exit() -> None:
    """Block until Ctrl+C or SIGTERM. Repeated signals are harmless."""
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    while not done.wait(0.5):  # periodic wake-up keeps signal handling responsive
        pass


def _load(args: argparse.Namespace) -> Config:
    config = load_config(args.config)
    if getattr(args, "engine", None):
        config.stt.engine = args.engine
    return config


def make_formatter(config: Config):
    from aivoicecontrol.dictation.postprocess import DictationFormatter

    d = config.dictation
    return DictationFormatter(
        config.language,
        d.punctuation,
        d.vocabulary,
        nonbreaking_spaces=d.nonbreaking_spaces,
        typographic_apostrophe=d.typographic_apostrophe,
    )


def cmd_run(args: argparse.Namespace) -> int:
    from aivoicecontrol.audio.capture import Recorder
    from aivoicecontrol.dictation import vad
    from aivoicecontrol.dictation.pipeline import DictationPipeline, Stage, Status
    from aivoicecontrol.platform import create_hotkey, create_text_injector
    from aivoicecontrol.stt import create_engine

    config = _load(args)
    injector = create_text_injector(config)
    hotkey = create_hotkey(config)
    engine = create_engine(config)

    recorder = Recorder(config.audio.input_device, max_duration_s=config.audio.max_capture_s)

    print(f"Chargement du moteur « {engine.name} »…", flush=True)
    t = time.perf_counter()
    engine.load()
    vad.warm_up()
    recorder.warm_up()
    print(f"Prêt en {time.perf_counter() - t:.1f}s.", flush=True)

    def show(s: Status) -> None:
        if s.raw and args.verbose:
            print(f"  brut : {s.raw}", flush=True)
        if s.stage is Stage.LISTENING:
            print("● écoute…", flush=True)
        elif s.stage is Stage.CANCELLED:
            print("✗ annulé", flush=True)
        elif s.stage is Stage.NO_SPEECH:
            print(f"∅ aucune parole détectée ({s.audio_s:.1f}s capturées)", flush=True)
        elif s.stage is Stage.TYPED:
            erased = f" ⌫{s.deleted}" if s.deleted else ""
            timing = f"{s.latency_s:.2f}s (parole {s.speech_s:.1f}s / capture {s.audio_s:.1f}s)"
            print(f"✓ {timing}{erased} : {s.text!r}", flush=True)
            if s.message:
                print(f"⚙ {s.message}", flush=True)
        elif s.stage is Stage.COMMAND:
            print(f"⚙ {s.text}", flush=True)
        elif s.stage is Stage.ERROR:
            print(f"⚠ erreur : {s.error}", flush=True)

    pipeline = DictationPipeline(
        engine,
        injector,
        recorder,
        formatter=make_formatter(config),
        on_status=show,
    )
    pipeline.start()
    hotkey.start(pipeline.on_start, pipeline.on_finish, pipeline.on_cancel)
    print(f"Maintenir {config.hotkey.dictation_key} pour dicter ; Ctrl+C pour quitter.", flush=True)
    try:
        wait_for_exit()
    finally:
        hotkey.stop()
        pipeline.stop()
    print("Arrêt.")
    return 0


def cmd_transcribe(args: argparse.Namespace) -> int:
    from aivoicecontrol.audio import read_wav
    from aivoicecontrol.dictation.vad import trim_silence
    from aivoicecontrol.stt import create_engine

    config = _load(args)
    if args.punctuation:
        config.dictation.punctuation = args.punctuation
    engine = create_engine(config)
    t = time.perf_counter()
    engine.load()
    print(f"[{engine.name}] prêt en {time.perf_counter() - t:.1f}s", file=sys.stderr)
    for path in args.files:
        formatter = make_formatter(config)  # each file is a separate dictation context
        prompt = args.prompt if args.prompt is not None else formatter.prompt
        audio = read_wav(path)
        t = time.perf_counter()
        if not args.no_vad:
            audio = trim_silence(audio)
        text = engine.transcribe(audio, prompt=prompt or None)
        if not args.raw and args.prompt is None and formatter.leading_mode_switch(text):
            text = engine.transcribe(audio, prompt=formatter.prompt)
        if not args.raw:
            text = formatter.format(text).text.rstrip(" ")
        print(f"{path.name}\t{time.perf_counter() - t:.2f}s\t{text!r}")
    return 0


def cmd_type(args: argparse.Namespace) -> int:
    from aivoicecontrol.platform import create_text_injector

    injector = create_text_injector(load_config(args.config))
    time.sleep(args.delay)
    injector.type_text(args.text)
    return 0


def cmd_hotkey(args: argparse.Namespace) -> int:
    from aivoicecontrol.platform import create_hotkey

    config = load_config(args.config)
    hotkey = create_hotkey(config)
    hotkey.start(
        on_start=lambda: print("▶ début de capture", flush=True),
        on_finish=lambda: print("■ fin de capture (à traiter)", flush=True),
        on_cancel=lambda: print("✗ capture annulée", flush=True),
    )
    print(f"Maintenir {config.hotkey.dictation_key} ; Ctrl+C pour quitter.", flush=True)
    try:
        wait_for_exit()
    finally:
        hotkey.stop()
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    import sounddevice as sd

    print("Micros :")
    default_in = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            mark = "*" if i == default_in else " "
            print(f" {mark} [{i}] {d['name']}")
    if sys.platform.startswith("linux"):
        from aivoicecontrol.platform.linux.evdev_hotkey import list_keyboards

        print("Claviers lisibles (raccourci) :")
        for path, name in list_keyboards() or [("-", "aucun : vérifier le groupe 'input'")]:
            print(f"   {path} {name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aivc", description="AIVoiceControl")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, help="configuration file (default: user config dir)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="push-to-talk dictation into the focused window")
    p.add_argument("--engine", choices=["local", "openai"], help="override the configured engine")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("transcribe", help="transcribe WAV files (16 kHz mono)")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--engine", choices=["local", "openai"], help="override the configured engine")
    p.add_argument("--prompt", help="style/vocabulary prompt (default: from the configuration)")
    p.add_argument("--punctuation", choices=["dictee", "auto"], help="override the punctuation mode")
    p.add_argument("--raw", action="store_true", help="print the transcription without post-processing")
    p.add_argument("--no-vad", action="store_true", help="do not trim silences")
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("type", help="type text into the focused window")
    p.add_argument("text")
    p.add_argument("--delay", type=float, default=3.0, help="seconds to wait before typing")
    p.set_defaults(func=cmd_type)

    p = sub.add_parser("hotkey", help="show push-to-talk hotkey events")
    p.set_defaults(func=cmd_hotkey)

    p = sub.add_parser("devices", help="list microphones and readable keyboards")
    p.set_defaults(func=cmd_devices)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
