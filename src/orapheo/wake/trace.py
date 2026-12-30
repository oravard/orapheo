"""Statistics of the hands-free listening (``orapheo journal --stats``): every alert of the name,
every capture and what came of it, the time spent listening.

One JSON line per event in ``<state dir>/wake.jsonl`` (``~/.local/state/orapheo/`` on Linux),
kept on this computer. By default **no text and no sound**: scores, durations, levels, outcomes.
``orapheo tray --wake-trace`` (a controlled test, never among other people) adds what Whisper
heard and keeps the sound of each alert and capture in ``<state dir>/wake-trace/<day>/``, to
replay them against a change of the detection.

Lines (``kind``):

- ``start``: the listening starts: the name, recognized in the voice or by transcription, the
  templates and their threshold, text and sound kept or not.
- ``listen``: every 10 minutes of audio, and when the listening stops: the time heard, the
  assistant speaking, capturing, speech in the room (Silero ≥ 0.5), the voice comparison
  running, the follow-ups opened, the room's level.
- ``alert``: the voice comparison found the name: its score, the take that matched, the name's
  level; confirmed by Whisper or not, the probability Whisper gave the name.
- ``capture``: a capture ended: how it started (``name``, ``transcribed``, ``follow_up``,
  ``answer``, ``catch_back``, ``resumed``) and how it ended (``request``, ``alone``: the name
  then nothing, ``too_long``, ``answer``, ``dictation``, ``key``, ``answered_otherwise``, ``bare``: a
  command without the name, as a follow-up).
- ``result``: a captured request transcribed: ``request`` (handed over), ``no_speech`` (nothing
  understood, a known hallucination, the name alone), ``error``; its words, the name in it,
  nothing but the dictation's vocabulary (Whisper writes it on noise).
- ``bare``: a short utterance said alone, transcribed to look for a command without the name
  (wake/bare.py): the command it is (or none), whether its keys were pressed (``acted``,
  absent when only observed), the listening's state, its length and level, Whisper's scores;
  its ``distance`` to the commands heard before when Whisper wrote none (wake/bare_voice.py),
  ``by_voice`` when that told the command; the transcription's time (``stt_s``); for a command
  done, the silence before its keys (``after_s``: the delay felt), ``alerted`` (first taken for
  the name) and ``cut_short`` (speech again within the 0.6 s after it: a sentence, maybe).
- ``result`` may also be ``not_called``: a doubtful alert (wake/voice.py, DOUBTFUL_SCORE), then no
  name in the request's text: dropped, nothing sent.
- ``muted``: a template set aside for the session (it sounds like the room's noise).

Each line has the wall-clock ``time`` (milliseconds), to put two computers' traces side by side.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
import weakref
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

LISTEN_EVERY_S = 600.0  # a ``listen`` line every so many seconds of audio

_keep_text_and_sound = False


def keep_text_and_sound(enabled: bool = True) -> None:
    """``--wake-trace``: what Whisper heard and the sound are kept, for this run."""
    global _keep_text_and_sound
    _keep_text_and_sound = enabled


def default_trace_path() -> Path:
    from orapheo.appdirs import state_dir

    return state_dir() / "wake.jsonl"


def default_sound_dir() -> Path:
    from orapheo.appdirs import state_dir

    return state_dir() / "wake-trace"


class WakeTrace:
    """Writes the lines; never raises (a failure is logged, the listening goes on). Called on
    the listening thread, except :meth:`link` and :meth:`result` (the transcription's)."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        text: bool | None = None,
        sound_dir: Path | None = None,
        info: dict[str, Any] | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.path = path or default_trace_path()
        self.text = _keep_text_and_sound if text is None else text  # text and sound kept
        self.sound_dir = sound_dir or default_sound_dir()
        self.info = dict(info or {})
        self._clock = clock
        self._lock = threading.Lock()
        self._run = clock().strftime("%Y%m%dT%H%M%S")
        self._numbers = itertools.count(1)
        self._tickets: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
        self.floor_db: float | None = None
        self._zero()

    def _zero(self) -> None:
        self._audio_s = self._busy_s = self._capture_s = self._speech_s = self._compare_s = 0.0
        self._follow_ups = 0

    def new_id(self) -> str:
        return f"{self._run}-{next(self._numbers)}"

    # --- writing ---------------------------------------------------------------------------

    def write(self, kind: str, **fields: Any) -> None:
        record = {"time": self._clock().isoformat(timespec="milliseconds"), "kind": kind, **fields}
        line = json.dumps(record, ensure_ascii=False)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError as exc:
            log.error("Wake trace not written (%s): %s", self.path, exc)

    def save(self, ident: str, what: str, audio: np.ndarray | None) -> str | None:
        """The sound, with ``--wake-trace`` only: its file name (in the day's folder)."""
        if not self.text or audio is None or audio.size == 0:
            return None
        from orapheo.audio.wav import to_wav_bytes

        folder = self.sound_dir / self._clock().strftime("%Y-%m-%d")
        name = f"{ident}-{what}.wav"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(to_wav_bytes(audio))
        except OSError as exc:
            log.error("Wake trace sound not written (%s): %s", folder, exc)
            return None
        return f"{folder.name}/{name}"

    # --- events ------------------------------------------------------------------------------

    def start(self, **fields: Any) -> None:
        if self.text:
            log.warning("Wake trace with text and sound: %s, %s", self.path, self.sound_dir)
        self.write("start", trace=self.text, **self.info, **fields)

    def stop(self) -> None:
        if self._audio_s > 0:
            self.listen()

    def tick(self, seconds: float, *, busy: bool, capturing: bool, speech: bool, comparing: bool) -> None:
        """One frame of audio received (listening thread)."""
        self._audio_s += seconds
        if busy:
            self._busy_s += seconds
        elif capturing:
            self._capture_s += seconds
        else:
            if speech:
                self._speech_s += seconds
            if comparing:
                self._compare_s += seconds
        if self._audio_s >= LISTEN_EVERY_S:
            self.listen()

    def follow_up(self) -> None:
        self._follow_ups += 1

    def listen(self) -> None:
        self.write(
            "listen",
            audio_s=round(self._audio_s, 1),
            busy_s=round(self._busy_s, 1),
            capture_s=round(self._capture_s, 1),
            speech_s=round(self._speech_s, 1),
            compare_s=round(self._compare_s, 1),
            follow_ups=self._follow_ups,
            floor_db=None if self.floor_db is None else round(self.floor_db, 1),
        )
        self._zero()

    def alert(self, ident: str, *, heard: str = "", clip: np.ndarray | None = None, **fields: Any) -> None:
        sound = self.save(ident, "alert", clip)
        extra = {"heard": heard} if self.text else {}
        self.write("alert", id=ident, **fields, **extra, **({"sound": sound} if sound else {}))

    def bare(self, ident: str, *, heard: str = "", clip: np.ndarray | None = None, **fields: Any) -> None:
        sound = self.save(ident, "bare", clip)
        extra = {"heard": heard} if self.text else {}
        self.write("bare", id=ident, **fields, **extra, **({"sound": sound} if sound else {}))

    def capture(self, ident: str, *, audio: np.ndarray | None = None, **fields: Any) -> None:
        sound = self.save(ident, "capture", audio)
        self.write("capture", id=ident, **fields, **({"sound": sound} if sound else {}))

    def link(self, ticket: Any, ident: str | None) -> None:
        """The request captured as ``ident`` was handed to the transcription with ``ticket``."""
        if ticket is not None and ident:
            try:
                with self._lock:
                    self._tickets[ticket] = ident
            except TypeError:  # (not weakly referable: not a Ticket)
                log.error("Wake trace: request not linked to its capture")

    def result(self, ticket: Any, stage: str, *, raw: str = "", **fields: Any) -> None:
        """What the transcription made of a captured request (any thread)."""
        with self._lock:
            ident = self._tickets.pop(ticket, None) if ticket is not None else None
        if ident is None:
            return
        extra = {"heard": raw} if self.text else {}
        self.write("result", id=ident, stage=stage, **fields, **extra)


# --- reading: the statistics -------------------------------------------------------------------


def read_trace(path: Path | None = None) -> list[dict[str, Any]]:
    """The trace's lines, oldest first; damaged ones skipped."""
    path = path or default_trace_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _duration(seconds: float) -> str:
    """« 2 h 05 min », « 12 min », « 40 s »."""
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def _rate(count: int, seconds: float) -> str:
    return f"{count / (seconds / 3600):.1f} par heure" if seconds >= 60 else "-"


def _spread(values: Iterable[float | None], digits: int = 2) -> str:
    """« médiane 0.31 (0.25 à 0.35) »: the median and the extremes."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return "-"
    return f"médiane {v[len(v) // 2]:.{digits}f} ({v[0]:.{digits}f} à {v[-1]:.{digits}f})"


START_LABELS = {
    "name": "après le prénom (voix)",
    "transcribed": "après le prénom (transcription)",
    "follow_up": "fenêtre de suite",
    "answer": "réponse à une question",
    "catch_back": "reprise après l'envoi",
    "resumed": "demande reprise et continuée",
}
END_LABELS = {
    "request": "demande",
    "alone": "prénom seul puis rien",
    "too_long": "trop longue",
    "answer": "réponse",
    "dictation": "dictée",
    "key": "touche ou arrêt",
    "answered_otherwise": "répondu autrement",
    "error": "erreur de la veille",
    "bare": "commande sans prénom",
    "suspend": "mise en veille du PC",
}
RESULT_LABELS = {
    "request": "envoyées",
    "no_speech": "rien de compris",
    "not_called": "écartées (prénom absent du texte)",
    "error": "erreur",
}


def wake_stats(records: list[dict[str, Any]]) -> list[str]:
    """Lines of statistics on the hands-free listening. ``records``: the trace's lines."""
    if not records:
        return ["Aucune écoute mains libres dans le journal de la veille."]
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        by_kind.setdefault(r.get("kind", ""), []).append(r)
    times = sorted(r.get("time", "") for r in records)
    starts = by_kind.get("start", [])
    lines = [
        f"Écoute mains libres, du {times[0][:16].replace('T', ' ')} au {times[-1][:16].replace('T', ' ')}"
    ]
    for s in starts[-1:]:
        how = (
            f"à la voix, {s.get('templates', '?')} prises, seuil {s.get('threshold', '?')}"
            if s.get("voice") else "par transcription"
        )  # fmt: skip
        traced = sum(1 for x in starts if x.get("trace"))
        lines.append(
            f"  prénom « {s.get('name', '?')} », {how} ; {len(starts)} démarrage(s)"
            + (f", dont {traced} avec texte et son" if traced else "")
        )
    listen = by_kind.get("listen", [])
    total = sum(r.get("audio_s", 0) for r in listen)
    heard = total - sum(r.get("busy_s", 0) + r.get("capture_s", 0) for r in listen)  # standby
    speech = sum(r.get("speech_s", 0) for r in listen)
    floors = [r.get("floor_db") for r in listen]
    lines.append(
        f"Écoute : {_duration(total)} (en veille {_duration(heard)}, assistant parlant "
        f"{_duration(sum(r.get('busy_s', 0) for r in listen))}, captures "
        f"{_duration(sum(r.get('capture_s', 0) for r in listen))}) ; parole dans la pièce "
        f"{_duration(speech)}, comparaison active {_duration(sum(r.get('compare_s', 0) for r in listen))} ; "
        f"bruit de fond {_spread(floors, 0)} dB"
    )

    alerts = by_kind.get("alert", [])
    confirmed = [a for a in alerts if a.get("confirmed")]
    refused = [a for a in alerts if not a.get("confirmed")]
    lines.append(
        f"Alertes du prénom : {len(alerts)} ({_rate(len(alerts), heard)} de veille, "
        f"{_rate(len(alerts), speech)} de parole) ; confirmées par Whisper {len(confirmed)} "
        f"({_rate(len(confirmed), heard)}), refusées {len(refused)}"
    )
    if alerts:
        lines.append(f"  score : confirmées {_spread(a.get('score') for a in confirmed)}")
        lines.append(f"          refusées   {_spread(a.get('score') for a in refused)}")
        lines.append(
            f"  probabilité du prénom (Whisper) : confirmées {_spread(a.get('name_prob') for a in confirmed)}"
        )
        written = [a for a in refused if a.get("name_prob") is not None]
        if written:
            lines.append(
                f"    refusées où Whisper a écrit le prénom ({len(written)}, pas en tête de phrase) : "
                f"{_spread(a.get('name_prob') for a in written)}"
            )
        echoes = [a for a in alerts if a.get("echo")]
        if echoes:
            kept = sum(a.get("echo") == "kept" for a in echoes)
            lines.append(
                f"  texte comme la commande de l'amorce, vérifié par deux autres amorces : {len(echoes)} "
                f"(gardées {kept}, refusées {len(echoes) - kept})"
            )
        above = [a.get("level_db", 0) - a["floor_db"] for a in confirmed if a.get("floor_db") is not None]
        lines.append(f"  niveau du prénom au-dessus du bruit : confirmées {_spread(above, 0)} dB")
        positions: dict[str, list[int]] = {}
        for a in alerts:
            pair = positions.setdefault(a.get("position") or "?", [0, 0])
            pair[0] += 1
            pair[1] += bool(a.get("confirmed"))
        lines.append(
            "  par prise : "
            + ", ".join(f"{p} {n} (confirmées {c})" for p, (n, c) in sorted(positions.items()))
        )

    captures = by_kind.get("capture", [])
    lines.append(f"Captures : {len(captures)}")
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in captures:
        groups.setdefault(c.get("start", "?"), []).append(c)
    for start, group in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        ends: dict[str, int] = {}
        for c in group:
            ends[c.get("end", "?")] = ends.get(c.get("end", "?"), 0) + 1
        detail = ", ".join(
            f"{END_LABELS.get(e, e)} {n}" for e, n in sorted(ends.items(), key=lambda kv: -kv[1])
        )
        lines.append(
            f"  {START_LABELS.get(start, start)} : {len(group)} ({detail}) ; durée "
            f"{_spread((c.get('duration_s') for c in group), 1)} s"
        )

    results = by_kind.get("result", [])
    if results:
        stages: dict[str, int] = {}
        for r in results:
            stages[r.get("stage", "?")] = stages.get(r.get("stage", "?"), 0) + 1
        lines.append(
            "Transcriptions des demandes : "
            + ", ".join(
                f"{RESULT_LABELS.get(s, s)} {n}" for s, n in sorted(stages.items(), key=lambda kv: -kv[1])
            )
        )
        start_of = {c.get("id"): c.get("start") for c in captures}
        sent = [r for r in results if r.get("stage") == "request"]
        vocabulary = sum(1 for r in sent if r.get("vocabulary_only"))
        named = [r for r in results if start_of.get(r.get("id")) == "name"]
        unnamed = sum(1 for r in named if not r.get("name_in_text"))
        lines.append(
            f"  envoyées réduites au vocabulaire (bruit) : {vocabulary} ; après une alerte confirmée, "
            f"sans le prénom dans la transcription : {unnamed} sur {len(named)}"
        )
    lines += _bare_stats(by_kind.get("bare", []), heard, speech)
    muted = by_kind.get("muted", [])
    if muted:
        lines.append(
            "Prises mises de côté (bruit de la pièce) : "
            + ", ".join(f"{m.get('position', '?')} n° {m.get('index', '?')}" for m in muted)
        )
    return lines


BARE_STATES = {"standby": "en veille", "follow_up": "fenêtre de suite"}


def _bare_stats(bare: list[dict[str, Any]], heard: float, speech: float) -> list[str]:
    """The commands without the name (wake/bare.py): observed, or done (``acted``)."""
    if not bare:
        return []
    found = [b for b in bare if b.get("command")]
    commands: dict[str, int] = {}
    for b in found:
        commands[b["command"]] = commands.get(b["command"], 0) + 1
    states: dict[str, int] = {}
    for b in found:
        states[b.get("state", "?")] = states.get(b.get("state", "?"), 0) + 1
    acted = sum(1 for b in found if b.get("acted"))
    observed = not any("acted" in b for b in bare)
    lines = [
        f"Commandes sans prénom{' (observation)' if observed else ''} : {len(bare)} énoncés courts "
        f"isolés transcrits "
        f"({_rate(len(bare), heard)} de veille, {_rate(len(bare), speech)} de parole) ; "
        f"reconnus comme commande {len(found)} ({_rate(len(found), heard)})"
        + ("" if observed else f", touches envoyées {acted}")
    ]
    if found:
        lines.append(
            "  "
            + ", ".join(f"{c} {n}" for c, n in sorted(commands.items(), key=lambda kv: -kv[1]))
            + " ; "
            + ", ".join(
                f"{BARE_STATES.get(s, s)} {n}" for s, n in sorted(states.items(), key=lambda kv: -kv[1])
            )
        )
        by_voice = sum(1 for b in found if b.get("by_voice"))
        if by_voice:
            lines.append(f"  dont {by_voice} au son seulement (mal transcrits par Whisper)")
        delays = [b["after_s"] for b in found if b.get("after_s") is not None]
        if delays:
            cut = sum(1 for b in found if b.get("cut_short"))
            lines.append(
                f"  silence avant les touches {_spread(delays, 2)} s"
                + (f" ; suivies aussitôt de parole {cut}" if cut else "")
            )
        lines.append(f"  durée {_spread((b.get('speech_s') for b in found), 2)} s")
        above = [
            b["level_db"] - b["floor_db"]
            for b in found
            if b.get("level_db") is not None and b.get("floor_db") is not None
        ]
        lines.append(f"  niveau au-dessus du bruit {_spread(above, 0)} dB")
        lines.append(f"  avg_logprob (Whisper) {_spread(b.get('avg_logprob') for b in found)}")
    others = [b for b in bare if not b.get("command")]
    if others:
        lines.append(f"  les autres : avg_logprob {_spread(b.get('avg_logprob') for b in others)}")
    return lines
