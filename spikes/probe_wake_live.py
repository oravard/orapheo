"""The standby on the live microphone, as the application opens it, with what each step sees.

The microphone is opened by the application's Recorder (configured input device, same host API
and rate), its blocks go to the real WakeListener (real Silero, the user's voice model, Whisper
turbo confirming), as in ``aivc tray``. After each utterance: its level, Silero's highest
probability and the best distance to the user's takes of the name (an alert needs less than the
model's threshold). Ctrl+C ends; the audio received (16 kHz, after the application's
resampling) is then saved to ``--save`` for spikes/bench_wake_soft.py ``--wav``.

The application must be quit (or « Mains libres » unchecked): it would answer too.

Usage:
    uv run python spikes/probe_wake_live.py --save /path/to/live.wav
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "spikes"))

from bench_wake_soft import Probe, level  # noqa: E402

from aivoicecontrol.audio.capture import Recorder  # noqa: E402
from aivoicecontrol.audio.wav import SAMPLE_RATE, StreamResampler, to_wav_bytes  # noqa: E402
from aivoicecontrol.config import load_config  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.listener import WakeEvent, WakeListener, WakeOptions  # noqa: E402
from aivoicecontrol.wake.names import name_starts_sentence  # noqa: E402
from aivoicecontrol.wake.vad import StreamingVad  # noqa: E402
from aivoicecontrol.wake.voice import Encoder, VoiceModel  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--save", type=Path, required=True, help="WAV file for the audio received")
    args = parser.parse_args()
    config = load_config()
    name = config.wake.name
    model = VoiceModel.for_name(name)
    if model is None:
        sys.exit(f"Pas de modèle de voix pour « {name} »")
    encoder = Encoder()
    encoder.load()
    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    prompt = get_rules(config.language).name_confirm_prompt.format(name=name)

    def confirm(audio, at):
        words = engine.transcribe_words(audio, prompt=prompt)
        ok = name_starts_sentence(words, name, at)
        text = "".join(w for w, _, _ in words).strip()
        print(f"    alerte → Whisper {'✓' if ok is not None else '✗'} « {text} »", flush=True)
        return ok

    def on_event(event, _audio):
        print(f"    événement : {event.name}", flush=True)
        if event is WakeEvent.WAKE:
            holder[0].reset()

    holder: list[WakeListener] = []
    probe = Probe(model, encoder)
    vad = StreamingVad()
    probs: list[float] = []
    real_vad = vad.__call__

    def vad_spy(frames):
        p = real_vad(frames)
        probs.extend(float(x) for x in p)
        return p

    listener = WakeListener(
        name, lambda a: "", on_event, vad=vad_spy, options=WakeOptions(), voice=probe, confirm=confirm
    )
    holder.append(listener)
    received: list[np.ndarray] = []
    to_16k = StreamResampler()
    lock = threading.Lock()

    def tap(chunk, rate):
        with lock:
            received.append(to_16k(chunk, rate))  # (a second resampler: same output)
        listener.push(chunk, rate)

    recorder = Recorder(config.audio.input_device, keep_open=True)
    recorder.set_listener(tap)
    listener.start()
    recorder.open()
    print(
        f"Micro « {config.audio.input_device or 'par défaut'} » ouvert à {recorder._stream_rate} Hz ; "
        f"modèle « {name} », seuil {model.threshold:.3f}. Parlez ; Ctrl+C pour finir.",
        flush=True,
    )
    t0 = time.monotonic()
    start = None  # index in ``received`` audio (samples) where the current utterance began
    try:
        while True:
            time.sleep(0.3)
            speaking = listener._speaking
            with lock:
                total = sum(len(c) for c in received)
            if speaking and start is None:
                start, probe.best, probs[:] = max(0, total - SAMPLE_RATE // 2), np.inf, []
            elif not speaking and start is not None and listener._silence >= 0.7:
                with lock:
                    audio = np.concatenate(received)[start:]
                print(
                    f"{time.monotonic() - t0:6.1f} s  phrase {len(audio) / SAMPLE_RATE:4.1f} s  "
                    f"niveau {level(audio):6.1f} dB  Silero max {max(probs, default=0):.2f}  "
                    f"écart min {probe.best:.3f}",
                    flush=True,
                )
                start = None
    except KeyboardInterrupt:
        pass
    finally:
        recorder.close()
        listener.stop()
        with lock:
            audio = np.concatenate(received) if received else np.zeros(0, np.float32)
        args.save.write_bytes(to_wav_bytes(audio))
        print(f"\n{len(audio) / SAMPLE_RATE:.0f} s enregistrées dans {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
