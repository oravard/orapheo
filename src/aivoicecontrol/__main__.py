"""Command-line entry point: ``aivc`` (or ``python -m aivoicecontrol``).

Development commands for now; the tray application comes in step 2.4.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from aivoicecontrol import __version__
from aivoicecontrol.config import load_config


def cmd_transcribe(args: argparse.Namespace) -> int:
    from aivoicecontrol.audio import read_wav
    from aivoicecontrol.stt import create_engine

    config = load_config(args.config)
    if args.engine:
        config.stt.engine = args.engine
    engine = create_engine(config)
    t = time.perf_counter()
    engine.load()
    print(f"[{engine.name}] prêt en {time.perf_counter() - t:.1f}s", file=sys.stderr)
    for path in args.files:
        audio = read_wav(path)
        t = time.perf_counter()
        text = engine.transcribe(audio, prompt=args.prompt)
        print(f"{path.name}\t{time.perf_counter() - t:.2f}s\t{text}")
    return 0


def cmd_type(args: argparse.Namespace) -> int:
    from aivoicecontrol.platform import create_text_injector

    injector = create_text_injector(load_config(args.config))
    time.sleep(args.delay)
    injector.type_text(args.text)
    return 0


def cmd_hotkey(args: argparse.Namespace) -> int:
    import threading

    from aivoicecontrol.platform import create_hotkey

    config = load_config(args.config)
    hotkey = create_hotkey(config)
    done = threading.Event()
    hotkey.start(
        on_start=lambda: print("▶ début de capture", flush=True),
        on_finish=lambda: print("■ fin de capture (à traiter)", flush=True),
        on_cancel=lambda: print("✗ capture annulée", flush=True),
    )
    print(f"Maintenir {config.hotkey.dictation_key} ; Ctrl+C pour quitter.", flush=True)
    try:
        done.wait()
    except KeyboardInterrupt:
        pass
    finally:
        hotkey.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aivc", description="AIVoiceControl")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, help="configuration file (default: user config dir)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("transcribe", help="transcribe WAV files (16 kHz mono)")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--engine", choices=["local", "openai"], help="override the configured engine")
    p.add_argument("--prompt", help="style/vocabulary prompt")
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("type", help="type text into the focused window")
    p.add_argument("text")
    p.add_argument("--delay", type=float, default=3.0, help="seconds to wait before typing")
    p.set_defaults(func=cmd_type)

    p = sub.add_parser("hotkey", help="show push-to-talk hotkey events")
    p.set_defaults(func=cmd_hotkey)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
