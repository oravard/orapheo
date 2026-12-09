"""Diagnostic recordings of streaming dictations (``[dictation] record_streams``, off by default).

To study what the streaming dictation types that was never said (coughs, « hmm », noises
transcribed as words): each dictation is kept, on this computer only, in
``<user state dir>/aivoicecontrol/streams/<date-time>/`` (``~/.local/state/…`` on Linux):

- ``audio.wav``: what the dictation heard, 16 kHz mono (not the assistant's own voice, which
  is not dictated): replayed through the real engine, it gives Whisper's scores again;
- ``probs.npy``: Silero's speech probability of each 32 ms frame;
- ``events.jsonl``: the transcription passes (buffer, prompt, words with their times) and the
  pieces typed, in the dictation's audio time.

These recordings hold what the user dictated: deleted after :data:`KEEP_DAYS` days. A
recording never stops the dictation: the first error turns it off.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from platformdirs import user_state_path

from aivoicecontrol.audio.wav import SAMPLE_RATE

if TYPE_CHECKING:
    from aivoicecontrol.dictation.stream import DictationEnd, Piece

log = logging.getLogger(__name__)

KEEP_DAYS = 14


def default_dir() -> Path:
    return user_state_path("aivoicecontrol") / "streams"


def prune(base: Path, keep_days: float = KEEP_DAYS) -> None:
    """Delete the recordings older than ``keep_days``."""
    limit = time.time() - keep_days * 86400
    try:
        folders = list(base.iterdir())
    except OSError:
        return
    for folder in folders:
        try:
            if folder.is_dir() and folder.stat().st_mtime < limit:
                shutil.rmtree(folder)
        except OSError:
            log.warning("Old dictation recording not deleted: %s", folder)


class StreamTrace:
    def __init__(self, folder: Path, *, mode: str) -> None:
        self.folder = folder
        self._ok = True
        self._probs: list[float] = []
        self._wav: wave.Wave_write | None = None
        self._events = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._wav = wave.open(str(folder / "audio.wav"), "wb")  # noqa: SIM115 - open until the end
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(SAMPLE_RATE)
            self._events = (folder / "events.jsonl").open("a", encoding="utf-8")
        except OSError as exc:
            self._fail(exc)
            return
        date = datetime.now().isoformat(timespec="seconds")
        self._event({"event": "start", "t": 0.0, "mode": mode, "date": date})
        log.info("Streaming dictation recorded in %s", folder)

    @classmethod
    def create(cls, *, mode: str, base: Path | None = None) -> StreamTrace:
        """A new recording, in a folder named after the date and time; old ones deleted."""
        base = base or default_dir()
        prune(base)
        name = datetime.now().strftime("%Y%m%d-%H%M%S")
        folder, n = base / name, 1
        while folder.exists():
            n += 1
            folder = base / f"{name}-{n}"
        return cls(folder, mode=mode)

    # --- called by the dictation ------------------------------------------------------------

    def frame(self, frame: np.ndarray, prob: float) -> None:
        if not self._ok or self._wav is None:
            return
        try:
            pcm = (np.clip(frame, -1.0, 1.0) * 32767).astype("<i2")
            self._wav.writeframes(pcm.tobytes())
            self._probs.append(prob)
        except Exception as exc:
            self._fail(exc)

    def transcribed(
        self, t: float, kind: str, buf_start: float, upto: float, prompt: str | None, words: list
    ) -> None:
        """A transcription pass: ``words`` as the engine gave them, times in the buffer."""
        self._event(
            {
                "event": "pass",
                "t": round(t, 3),
                "kind": kind,
                "buf_start": round(buf_start, 3),
                "upto": round(upto, 3),
                "prompt": prompt,
                "words": [[w[0], round(w[1], 3), round(w[2], 3)] for w in words],
            }
        )

    def typed(self, t: float, piece: Piece) -> None:
        self._event(
            {
                "event": "typed",
                "t": round(t, 3),
                "text": piece.text,
                "raw": piece.raw,
                "backspaces": piece.backspaces,
                "message": piece.message,
            }
        )

    def end(self, t: float, reason: DictationEnd) -> None:
        if self._wav is None and self._events is None:
            return
        self._event({"event": "end", "t": round(t, 3), "reason": reason.value})
        try:
            if self._probs:
                np.save(self.folder / "probs.npy", np.asarray(self._probs, dtype=np.float16))
        except Exception as exc:
            self._fail(exc)
        self._close()

    # ---------------------------------------------------------------------------------------

    def _event(self, data: dict[str, Any]) -> None:
        if not self._ok or self._events is None:
            return
        try:
            self._events.write(json.dumps(data, ensure_ascii=False) + "\n")
            self._events.flush()
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        if self._ok:
            log.warning("Dictation recording stopped: %s", exc)
        self._ok = False

    def _close(self) -> None:
        for f in (self._wav, self._events):
            try:
                if f is not None:
                    f.close()
            except Exception:
                pass
        self._wav = self._events = None
