"""A second chance for the commands without the name (wake/bare.py), by the sound itself.

Said quickly or softly, « plus bas » is sometimes written « C'est bon. » or « Cuba. » by Whisper,
although it sounds like all the « plus bas » said before. The sound of each command Whisper did
recognize is therefore kept (the last ``KEPT`` per phrase, as the representations of
wake/voice.py, not as audio); a short utterance Whisper does not take for a command is compared
with them. Nothing to record: the takes come from the use itself, stay recent (takes of another
evening resemble less), and follow the words the user chooses. An utterance found this way is not
learned: a mistake must not lead to others.

A command is found when ``AGREE`` of its takes are closer than ``THRESHOLD``. Replayed in order
on the short utterances said alone of 21 and 22 December 2026 (1 025, of which 42 commands
recognized by Whisper): the 2 commands it missed once three takes were known are both found, no
false alarm. With a single close take, 3; with a cheaper computation (the utterance encoded at
once, or with less context), 7 or more: the representations are made as for the name.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import numpy as np

from orapheo.appdirs import data_dir, replace_file
from orapheo.audio.wav import SAMPLE_RATE
from orapheo.wake.bare import FRAME_S, BareOptions
from orapheo.wake.names import tokens
from orapheo.wake.voice import CONTEXT_S, ENCODER_ID, HOP_S, STEP_S, FeatureStream, sdtw

log = logging.getLogger(__name__)

KEPT = 12  # takes kept per phrase
NEEDED = 3  # takes known before a phrase is looked for
AGREE = 2  # this many takes must be close...
THRESHOLD = 0.20  # ... under this mean distance
SHORTEST = 5  # representations (0.1 s): a match cannot be shorter
ROOM_S = 0.45  # the utterance's last moments: the room alone
MARGIN_S = (0.03, 0.08)  # kept around the speech, before and after


def phrase_key(text: str) -> str:
    return " ".join(tokens(text))


def takes_path() -> Path:
    return data_dir() / "bare-commands.npz"  # (not in voice/: one file per name there)


class CommandVoice:
    """The sounds of the commands recognized so far. Used on the listening thread only."""

    def __init__(
        self,
        encoder: Callable[[np.ndarray], np.ndarray],
        path: Path | None = None,
        options: BareOptions | None = None,
    ) -> None:
        self.encoder = encoder
        self.path = path or takes_path()
        self.options = options or BareOptions()
        self._takes: dict[str, list[np.ndarray]] | None = None  # read at the first use

    @property
    def takes(self) -> dict[str, list[np.ndarray]]:
        if self._takes is None:
            self._takes = self._read()
        return self._takes

    def guess(self, audio: np.ndarray, commands: tuple) -> tuple[object | None, float | None]:
        """The command ``audio`` (IsolatedUtterance's) sounds like, or None, and its distance
        (None: not enough takes yet)."""
        known = [
            (command, takes)
            for command in commands
            for phrase in command.phrases
            if len(takes := self.takes.get(phrase_key(phrase), [])) >= NEEDED
        ]
        if not known:
            return None, None
        feats = self._features(audio)
        best, found = np.inf, None
        for command, takes in known:
            distances = sorted(float(sdtw(t, feats)[0][SHORTEST:].min(initial=np.inf)) for t in takes)
            if distances[AGREE - 1] < best:
                best, found = distances[AGREE - 1], command
        return (found if best < THRESHOLD else None), (best if np.isfinite(best) else None)

    def learn(self, audio: np.ndarray, speech_s: float, text: str, commands: tuple) -> None:
        """``audio``, recognized by Whisper as the command ``text``, ``speech_s`` long."""
        tail = np.ceil(self.options.after_s / FRAME_S - 1e-6) * FRAME_S  # the silence that ended it
        end = len(audio) / SAMPLE_RATE - tail
        first = max(0, int((end - speech_s - MARGIN_S[0]) / HOP_S))
        take = self._features(audio)[first : int((end + MARGIN_S[1]) / HOP_S)]
        if len(take) <= SHORTEST:
            return
        phrases = {phrase_key(p) for command in commands for p in command.phrases}
        takes = {p: t for p, t in self.takes.items() if p in phrases}  # words changed: forgotten
        key = phrase_key(text)
        takes[key] = [*takes.get(key, []), take][-KEPT:]
        self._takes = takes
        self._write()

    def _features(self, audio: np.ndarray) -> np.ndarray:
        """Representations of the utterance as the stream gives them, the room before it (its
        own last moments, repeated) as context."""
        room = audio[-int(ROOM_S * SAMPLE_RATE) :]
        room = np.concatenate([room, room[::-1]])  # (no jump where it is repeated)
        context = np.resize(room, int((CONTEXT_S + STEP_S) * SAMPLE_RATE))
        stream = FeatureStream(self.encoder)
        stream.skip(context)
        blocks = stream.push(np.pad(audio, (0, -len(audio) % int(STEP_S * SAMPLE_RATE))))
        return np.concatenate(blocks)[: int(len(audio) / SAMPLE_RATE / HOP_S)]

    # --- kept on this computer ---------------------------------------------------------------

    def _read(self) -> dict[str, list[np.ndarray]]:
        if not self.path.exists():
            return {}
        takes: dict[str, list[np.ndarray]] = {}
        try:
            with np.load(self.path) as z:
                meta = json.loads(str(z["meta"]))
                if meta["encoder"] != ENCODER_ID:
                    return {}
                for i, phrase in enumerate(meta["phrases"]):
                    takes.setdefault(phrase, []).append(z[f"t{i}"].astype(np.float32))
        except Exception:
            log.exception("Sounds of the commands unreadable, learned again: %s", self.path)
            return {}
        return takes

    def _write(self) -> None:
        flat = [(phrase, take) for phrase, takes in self.takes.items() for take in takes]
        meta = {"encoder": ENCODER_ID, "phrases": [phrase for phrase, _ in flat]}
        arrays = {f"t{i}": take.astype(np.float16) for i, (_, take) in enumerate(flat)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.npz")
        np.savez(tmp, meta=np.array(json.dumps(meta)), **arrays)
        replace_file(tmp, self.path)
