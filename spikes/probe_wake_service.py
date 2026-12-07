"""The application's own standby, watched from inside: what it saw at each utterance.

Starts the real application with the user's configuration, either the DictationService alone
(as ``aivc run``: hotkeys, microphone, hands-free listening, speech, voice commands) or, with
``--tray``, the whole tray application (``aivc -v tray``). Its WakeListener is watched: for each
stretch of sound where Silero hears some voice (>= 0.1), once it ends:

- Silero's highest probability, the best distance to the user's takes of the name (an alert
  needs less than the model's threshold);
- the share of frames ignored because the assistant was « busy » (speaking, or just spoke);
- the listener's states that make an alert ignored (a capture, an answer awaited, a follow-up,
  a request just sent, a dictation).

Requests are really carried out (as in the application). Ctrl+C ends (``--tray``: « Quitter »).

Usage:
    uv run python spikes/probe_wake_service.py [--tray]
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.wake.listener import FRAME_S, WakeListener  # noqa: E402
from aivoicecontrol.wake.voice import VoiceMatcher, sdtw  # noqa: E402

T0 = time.monotonic()
_compare = VoiceMatcher._compare
_frame = WakeListener._frame


def compare(self, new: int):
    """The real comparison, also keeping its best distance, alert or not."""
    if len(self._feats) >= 2:
        for _, template in self.model.templates:
            cost, _ = sdtw(template, self._feats)
            self.best = min(getattr(self, "best", np.inf), float(cost[-new:].min()))
    return _compare(self, new)


def frame(self, chunk, prob):
    """The real frame analysis, summed up for each stretch of voice."""
    s = self.__dict__.setdefault("_probe", {"on": False})
    voiced = prob >= 0.1
    if voiced and not s["on"]:
        s.update(on=True, quiet=0.0, max=0.0, n=0, busy=0, flags=set())
        if self._voice is not None:
            self._voice.best = np.inf
    if s["on"]:
        s["n"] += 1
        s["max"] = max(s["max"], prob)
        s["busy"] += bool(self.busy())
        for flag, value in (
            ("capture", self._capture),
            ("réponse attendue", self._answer_to),
            ("suite", self._follow_until),
            ("demande envoyée", self._sent),
            ("dictée", self._dictation),
            ("alerte en cours", self._alert),
        ):
            if value is not None:
                s["flags"].add(flag)
        s["quiet"] = 0.0 if voiced else s["quiet"] + FRAME_S
    _frame(self, chunk, prob)
    if s["on"] and s["quiet"] >= 1.0:
        s["on"] = False
        best = getattr(self._voice, "best", np.inf) if self._voice is not None else float("nan")
        voice = "" if self._voice is not None else "  COMPARAISON ABSENTE"
        print(
            f"PROBE {time.monotonic() - T0:6.1f} s  son {s['n'] * FRAME_S:4.1f} s  "
            f"Silero max {s['max']:.2f}  écart min {best:.3f}  "
            f"occupé {100 * s['busy'] // max(1, s['n'])} %  "
            f"états {', '.join(sorted(s['flags'])) or '-'}{voice}",
            flush=True,
        )


VoiceMatcher._compare = compare
WakeListener._frame = frame


def run_service() -> int:
    from aivoicecontrol.config import load_config
    from aivoicecontrol.dictation.service import DictationService

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    service = DictationService(load_config(), lambda s: print(f"    statut : {s}", flush=True))
    service.load()
    service.start()
    if service._wake is None:
        sys.exit("Mains libres inactif : rien à observer")
    print("\nVeille observée. Parlez ; Ctrl+C pour finir.\n", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--tray", action="store_true", help="the whole tray application")
    args = parser.parse_args()
    if args.tray:
        from aivoicecontrol.__main__ import main as aivc

        return aivc(["-v", "tray"])
    return run_service()


if __name__ == "__main__":
    sys.exit(main())
