"""Replay of the recorded corpora in the real standby, name recognized in the user's voice.

The voice model is built by the real tuning (wake/voice.py, ``build_voice``) from one series of
the tuning takes (``tune-near/usual/far_take<N>``); every other recording is then fed to the
real WakeListener 0.1 s at a time (real Silero, real encoder, real comparison, Whisper turbo
confirming the name), and each request is transcribed as the pipeline does. Labels: the name's
place found in spike 4.4 (spikes/results/wake_match_labels.json).

Usage:
    uv run python spikes/replay_voice.py [--take 1] [--only PREFIX ...]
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
sys.path.insert(0, str(ROOT / "spikes"))

from bench_wake_match import LABELS, attach_labels, load_recs  # noqa: E402

from aivoicecontrol.audio.wav import SAMPLE_RATE  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.listener import WakeEvent, WakeListener, WakeOptions  # noqa: E402
from aivoicecontrol.wake.names import from_name, name_prompt, name_starts_sentence, strip_name  # noqa: E402
from aivoicecontrol.wake.vad import StreamingVad  # noqa: E402
from aivoicecontrol.wake.voice import Encoder, VoiceMatcher, build_voice  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--take", type=int, default=1, help="tuning takes used for the model")
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--before", type=float, default=None, help="confirm_before_s")
    parser.add_argument("--after", type=float, default=None, help="confirm_after_s")
    args = parser.parse_args()

    recs = load_recs()
    attach_labels(recs)
    labels = json.loads(LABELS.read_text(encoding="utf-8"))
    by_key = {r.key: r for r in recs}
    encoder = Encoder()
    encoder.load()
    recordings = {p: by_key[f"tune-{p}_take{args.take}"].audio for p in ("near", "usual", "far")}
    calibration = by_key["far-neg1_take1"].audio  # « Il faudrait penser à acheter du pain ce soir »
    t = time.perf_counter()
    model, tuning = build_voice("Jason", recordings, encoder, calibration)
    print(f"Réglage ({time.perf_counter() - t:.1f} s) : {len(model.templates)} modèles, seuil {model.threshold:.3f}")
    print(f"  prises {tuning.takes}, écartées {tuning.outliers}, phrase sans prénom {tuning.closest_other}")
    for w in tuning.warnings:
        print("  !", w)

    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    rules = get_rules("fr")
    confirm_prompt = rules.name_confirm_prompt.format(name="Jason")
    request_prompt = name_prompt("Jason", rules.command_style)
    vad = StreamingVad()
    found = missed = false = reals = 0
    delays = []
    for r in recs:
        if r.key.startswith("tune-") and r.take == args.take:
            continue
        if args.only and not any(r.key.startswith(p) for p in args.only):
            continue
        names = r.names
        events: list[tuple[str, float, object]] = []
        heard: list[str] = []

        def confirm(audio, at, heard=heard):
            words = engine.transcribe_words(audio, prompt=confirm_prompt)
            heard.append("".join(w for w, _, _ in words).strip())
            return name_starts_sentence(words, "Jason", at)

        listener: WakeListener

        base = [0.0]  # reset() sets the listener's clock back to 0

        def on_event(event, audio, events=events, base=base):
            events.append((event, base[0] + listener._time, audio))
            if event is WakeEvent.WAKE and r.key.startswith("tune-"):
                base[0] += listener._time
                listener.reset()  # names in a row: each one counts

        vad.reset()
        options = WakeOptions()
        if args.before is not None:
            options.confirm_before_s = args.before
        if args.after is not None:
            options.confirm_after_s = args.after
        listener = WakeListener(
            "Jason", lambda a: "", on_event, vad=vad, options=options,
            voice=VoiceMatcher(model, encoder), confirm=confirm,
        )  # fmt: skip
        audio = np.concatenate([r.audio, np.zeros(int(3.0 * SAMPLE_RATE), dtype=np.float32)])
        step = int(0.1 * SAMPLE_RATE)
        for i in range(0, len(audio), step):
            listener.feed(audio[i : i + step])
        wakes = [t for e, t, _ in events if e is WakeEvent.WAKE]
        requests = [a for e, _, a in events if e is WakeEvent.REQUEST]
        hit = []
        for s, e in names:
            w = [t for t in wakes if s - 0.3 <= t <= e + 3.0]
            hit.append(bool(w))
            if w and r.wake:
                delays.append(w[0] - e)
        fa = [t for t in wakes if not any(s - 0.3 <= t <= e + 3.0 for s, e in names)]
        if r.wake:
            found += sum(hit)
            missed += len(hit) - sum(hit)
        else:
            reals += sum(hit)
        false += len(fa)
        texts = []
        if not r.key.startswith("tune-"):
            for a in requests:
                raw = engine.transcribe(a, prompt=request_prompt)
                texts.append(strip_name(from_name(raw, "Jason"), "Jason"))
        flag = ""
        if r.wake and not all(hit):
            flag = "  <-- manqué"
        if not r.wake and any(hit):
            flag = "  <-- vrai Jason retenu"
        if fa:
            flag += f"  <-- faux réveil à {', '.join(f'{t:.1f}' for t in fa)} s"
        shown = r.wake or flag or heard
        if shown:
            print(f"{r.key:28s} prénoms {sum(hit)}/{len(hit)}  demandes {texts}{flag}")
            if (flag or not all(hit)) and heard:
                print(f"{'':28s} entendu : {heard}")
    print(
        f"\nPrénoms {found}/{found + missed}, vrais Jason retenus {reals}, faux réveils {false}; "
        f"délai après le prénom : moyen {np.mean(delays):.2f} s, max {np.max(delays):.2f} s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
