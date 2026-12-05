#!/usr/bin/env python3
"""Interactive recorder for the French test corpora.

Reads tests/corpus/sentences.json (dictation; --corpus for another file, such as
tests/corpus/wake.json for the assistant's name), shows each sentence, and records it with
pw-record (PipeWire) as 16 kHz mono WAV into tests/corpus/audio/.

Usage:
    python3 scripts/record_corpus.py              # record everything, 2 takes each
    python3 scripts/record_corpus.py --takes 1
    python3 scripts/record_corpus.py dict-01 amb-01   # only these items
    python3 scripts/record_corpus.py --redo dict-01   # overwrite existing takes
    python3 scripts/record_corpus.py --corpus tests/corpus/wake.json

Existing recordings are skipped, so the script can be stopped and resumed.
Standard library only: runs with the system python3.
"""

import argparse
import json
import signal
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus" / "sentences.json"
AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"

BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
RESET = "\033[0m"


def wav_duration(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def record(path: Path) -> bool:
    """Record until the user presses Enter. Returns False if aborted."""
    input(f"  {DIM}[Entrée] pour démarrer l'enregistrement…{RESET}")
    proc = subprocess.Popen(
        ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        input(f"  {RED}● Enregistrement en cours{RESET} — [Entrée] pour arrêter")
    except (KeyboardInterrupt, EOFError):
        proc.send_signal(signal.SIGINT)
        proc.wait()
        path.unlink(missing_ok=True)
        return False
    proc.send_signal(signal.SIGINT)  # SIGINT lets pw-record finalize the WAV header
    _, err = proc.communicate(timeout=5)
    if not path.exists() or path.stat().st_size <= 44:
        print(f"  {RED}Échec de l'enregistrement.{RESET} {err.decode(errors='replace').strip()}")
        path.unlink(missing_ok=True)
        return True
    print(f"  {GREEN}✓ {path.name}{RESET} ({wav_duration(path):.1f} s)")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("ids", nargs="*", help="only record these item ids")
    parser.add_argument("--takes", type=int, default=2, help="takes per item (default: 2)")
    parser.add_argument("--redo", action="store_true", help="overwrite existing takes")
    parser.add_argument("--corpus", type=Path, default=CORPUS, help="sentences file (JSON)")
    args = parser.parse_args()

    items = json.loads(args.corpus.read_text(encoding="utf-8"))["items"]
    if args.ids:
        unknown = set(args.ids) - {it["id"] for it in items}
        if unknown:
            print(f"Identifiants inconnus : {', '.join(sorted(unknown))}")
            return 1
        items = [it for it in items if it["id"] in args.ids]

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    total = len(items)
    print(f"{BOLD}Corpus {args.corpus.name} — {total} phrases{RESET}")
    print(f"{DIM}Les passages entre [crochets] sont des consignes : ne pas les lire.")
    print(f"Après chaque prise : [Entrée] suivant, r refaire, e écouter, q quitter.{RESET}")

    for n, item in enumerate(items, 1):
        takes = item.get("takes", args.takes)
        for take in range(1, takes + 1):
            path = AUDIO_DIR / f"{item['id']}_take{take}.wav"
            if path.exists() and not args.redo:
                continue
            print(
                f"\n{BOLD}[{n}/{total}] {item['id']}{RESET} — {item['category']}"
                f" {DIM}(prise {take}/{takes}){RESET}"
            )
            print(f"\n    {BOLD}{item['read']}{RESET}\n")
            while True:
                if not record(path):
                    print("\nInterrompu.")
                    return 130
                choice = (
                    input(f"  {DIM}[Entrée] suivant · r refaire · e écouter · q quitter :{RESET} ")
                    .strip()
                    .lower()
                )
                while choice == "e" and path.exists():
                    subprocess.run(["pw-play", str(path)], check=False)
                    choice = (
                        input(f"  {DIM}[Entrée] suivant · r refaire · q quitter :{RESET} ").strip().lower()
                    )
                if choice == "q":
                    print("Arrêt. Relancer le script reprendra là où vous vous êtes arrêté.")
                    return 0
                if choice != "r":
                    break
                path.unlink(missing_ok=True)

    print(f"\n{GREEN}Terminé.{RESET} Enregistrements dans {AUDIO_DIR}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrompu.")
        sys.exit(130)
