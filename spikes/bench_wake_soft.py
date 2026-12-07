"""The name said in a low voice (tests/corpus/wake_soft.json): which step misses it?

Each recording is fed to the real WakeListener 0.1 s at a time, with the user's saved voice
model (~/.local/share/aivoicecontrol/voice/<name>.npz), real Silero, real encoder and Whisper
turbo confirming the name, as in the application. For each take:

- **level**: the speech's loudness (95th percentile of the 32 ms frames, dBFS) and Silero's
  highest probability (the comparison runs only while Silero hears some voice, >= 0.1);
- **comparison**: the best distance to the user's takes of the name, threshold or not (an
  alert needs less than the model's threshold);
- **confirmation**: what Whisper heard around each alert, and whether the name starts a
  sentence;
- **wakes**: names that woke the assistant, out of the names said.

Usage:
    uv run python spikes/bench_wake_soft.py [--name lucia] [--only soft-cmd ...]
    uv run python spikes/bench_wake_soft.py --wav live.wav   # any recording (spikes/probe_wake_live.py)
    uv run python spikes/bench_wake_soft.py --aged 60 --reset 0   # after a minute of standby

``--aged S``: each take follows S seconds of the room's noise (tests/corpus/audio/near-silence),
as when the standby has been waiting; ``--reset R``: Silero's state forgotten after R seconds
without speech (0: never; wake/vad.py). ``--corpus``: another wake corpus (wake_tune…).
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
from aivoicecontrol.config import load_config  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.listener import WakeEvent, WakeListener, WakeOptions  # noqa: E402
from aivoicecontrol.wake.names import name_starts_sentence  # noqa: E402
from aivoicecontrol.wake.vad import FRAME, StreamingVad  # noqa: E402
from aivoicecontrol.wake.voice import Encoder, VoiceMatcher, VoiceModel, sdtw  # noqa: E402

CORPUS = ROOT / "tests" / "corpus" / "wake_soft.json"
AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"


class Probe(VoiceMatcher):
    """The real matcher, also keeping its best distance, alert or not."""

    best = np.inf

    def _compare(self, new: int):
        if len(self._feats) >= 2:
            for _, template in self.model.templates:
                cost, _ = sdtw(template, self._feats)
                self.best = min(self.best, float(cost[-new:].min()))
        return super()._compare(new)


def level(audio: np.ndarray) -> float:
    n = len(audio) // FRAME
    rms = np.sqrt(np.mean(audio[: n * FRAME].reshape(n, FRAME) ** 2, axis=1) + 1e-12)
    return float(20 * np.log10(np.percentile(rms, 95)))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--name", default=None, help="the voice model (default: the configured name)")
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--wav", type=Path, nargs="*", default=[], help="replay these files instead")
    parser.add_argument("--aged", type=float, default=0.0, help="seconds of room noise before each take")
    parser.add_argument("--reset", type=float, default=None, help="Silero's reset delay (default: shipped)")
    parser.add_argument("--corpus", default="wake_soft", help="tests/corpus/<name>.json")
    args = parser.parse_args()
    name = args.name or load_config().wake.name
    model = VoiceModel.for_name(name)
    if model is None:
        sys.exit(f"Pas de modèle de voix pour « {name} »")
    print(f"Modèle « {name} » ({model.created}) : {len(model.templates)} prises, seuil {model.threshold:.3f}")
    encoder = Encoder()
    encoder.load()
    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    prompt = get_rules("fr").name_confirm_prompt.format(name=name)  # as the app: the configured spelling
    vad = StreamingVad() if args.reset is None else StreamingVad(args.reset)
    corpus = CORPUS.with_name(f"{args.corpus}.json")
    items = json.loads(corpus.read_text(encoding="utf-8"))["items"]
    room = read_wav(AUDIO_DIR / "near-silence_take1.wav")
    lead = np.tile(room, int(args.aged * SAMPLE_RATE // len(room)) + 1)[: int(args.aged * SAMPLE_RATE)]
    if args.wav:
        items = [{"id": str(w), "category": "fichier", "wake": True, "names": 0} for w in args.wav]
    totals: dict[str, list[int]] = {}
    for item in items:
        if args.only and not any(item["id"].startswith(p) for p in args.only):
            continue
        paths = [Path(item["id"])] if args.wav else sorted(AUDIO_DIR.glob(f"{item['id']}_take*.wav"))
        for path in paths:
            audio = np.concatenate([lead, read_wav(path)])
            heard: list[str] = []
            events: list[WakeEvent] = []

            def confirm(a, at, heard=heard):
                words = engine.transcribe_words(a, prompt=prompt)
                ok = name_starts_sentence(words, name, at)
                text = "".join(w for w, _, _ in words).strip()
                heard.append(f"{'✓' if ok is not None else '✗'} « {text} »")
                return ok

            holder: list[WakeListener] = []

            def on_event(event, _audio, events=events, holder=holder):
                events.append(event)
                if event is WakeEvent.WAKE:
                    holder[0].reset()  # names in a row: each one counts

            vad.reset()
            probe = Probe(model, encoder)
            listener = WakeListener(
                name, lambda a: "", on_event, vad=vad, options=WakeOptions(), voice=probe, confirm=confirm
            )
            holder.append(listener)
            fresh = StreamingVad() if args.reset is None else StreamingVad(args.reset)
            probs = fresh(audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME))[len(lead) // FRAME :]
            fed = np.concatenate([audio, np.zeros(3 * SAMPLE_RATE, dtype=np.float32)])
            step = int(0.1 * SAMPLE_RATE)
            for i in range(0, len(fed), step):
                listener.feed(fed[i : i + step])
            wakes = events.count(WakeEvent.WAKE)
            said = item.get("names", 1 if item["wake"] else 0)
            key = item["category"]
            t = totals.setdefault(key, [0, 0, 0])
            t[0] += min(wakes, said)
            t[1] += said
            t[2] += max(0, wakes - said)
            mark = "" if (wakes >= said if item["wake"] else wakes == 0) else "  <--"
            print(
                f"{path.stem:18s} niveau {level(audio[len(lead) :]):6.1f} dB  Silero max {probs.max():.2f}  "
                f"écart min {probe.best:.3f}  réveils {wakes}/{said}{mark}"
            )
            for h in heard:
                print(f"{'':18s} alerte → Whisper {h}")
    print("\nPar catégorie (réveils / prénoms dits, réveils en trop) :")
    for key, (ok, said, extra) in totals.items():
        print(f"  {key:32s} {ok}/{said}  en trop {extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
