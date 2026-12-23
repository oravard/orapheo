"""Commands without the name (« plus haut », « plus bas ») recognized like the wake name:
the sound compared with the user's own recordings, instead of a transcription by Whisper.

Runs beside the application (which may stay open: it is the other method being compared) and
presses no key. Two ways of using the comparison are measured at once:

- **isolated**: only the short utterances said alone (wake/bare.py, the application's rule);
- **stream**: anywhere in what is heard, sentences included, as for the name.

Everything is noted with loose thresholds; the thresholds are chosen afterwards, by ``report``.
What Whisper heard at the same moment is read from the application's trace (``orapheo tray
--wake-trace``, with ``[wake] bare_commands`` "on" or "observe").

Usage, in this order:
    uv run python spikes/bare_templates.py record        # each phrase said 5 times
    uv run python spikes/bare_templates.py try           # 20 phrases asked, one by one: detection
    uv run python spikes/bare_templates.py listen        # in the background, for hours: false alarms
    uv run python spikes/bare_templates.py review        # listen again to the doubtful sounds
    uv run python spikes/bare_templates.py report

The recordings and sounds stay on this computer: ~/.local/state/orapheo/bare-templates/
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import queue
import random
import subprocess
import sys
import time
from pathlib import Path

import orapheo  # noqa: F401  (first: limits numpy's threads)

# isort: split
import numpy as np

from orapheo.appdirs import state_dir
from orapheo.audio.capture import Recorder
from orapheo.audio.wav import SAMPLE_RATE, StreamResampler, read_wav, to_wav_bytes
from orapheo.config import load_config
from orapheo.wake.bare import IsolatedUtterance
from orapheo.wake.vad import FRAME, StreamingVad
from orapheo.wake.voice import (
    CONTEXT_S,
    HOP_S,
    Encoder,
    FeatureStream,
    VoiceModel,
    sdtw,
    stream_features,
)

PHRASES = {"pageup": "plus haut", "pagedown": "plus bas"}
FOLDER = state_dir() / "bare-templates"
MODEL = FOLDER / "templates.npz"
EVENTS = FOLDER / "events.jsonl"
LABELS = FOLDER / "labels.jsonl"

SHOWN = 0.19  # shown as recognized while listening (first estimate, 21-22 December's sounds)
OUTLIER = 0.32  # a take this far from all the others is a bad one
STREAM_LOOSE = 0.26  # closest match in the stream noted under this distance
REVIEW = 0.24  # sounds closer than this are played by ``review``
THRESHOLDS = (0.14, 0.16, 0.17, 0.18, 0.19, 0.20, 0.21, 0.22, 0.24)
VOICE_PROB, VOICE_ACTIVE_S = 0.1, 2.5  # the comparison runs around speech (WakeOptions)
FRAME_S = FRAME / SAMPLE_RATE
SAME_S = 2.0  # two events this close are the same words
TRY_WINDOW_S = 4.0


def now() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


def seconds(stamp: str) -> float:
    return dt.datetime.fromisoformat(stamp).timestamp()


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append(path: Path, line: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def best_of(scores: dict[str, list[float]]) -> tuple[float, str]:
    """Closest command: (distance, command)."""
    return min((min(values, default=np.inf), command) for command, values in scores.items())


class Comparison:
    """The microphone's audio compared with the templates; ``on_event(dict, audio)``."""

    def __init__(self, model: VoiceModel, encoder: Encoder, on_event) -> None:
        self.templates = model.templates  # (command, representations)
        self.encoder = encoder
        self.on_event = on_event
        self.vad = StreamingVad()
        self.isolated = IsolatedUtterance()
        self.stream = FeatureStream(encoder)
        self.feats = np.zeros((0, 512), dtype=np.float32)
        self.recent: collections.deque[np.ndarray] = collections.deque(maxlen=round(6 / FRAME_S))
        self.leftover = np.zeros(0, dtype=np.float32)
        self.time = 0.0
        self.last_voice = -1e9
        self.speaking = False
        self.peak: dict | None = None  # the closest match in the stream, until it is over
        self.peak_audio = np.zeros(0, dtype=np.float32)

    def feed(self, audio: np.ndarray) -> None:
        audio = np.concatenate([self.leftover, audio])
        whole = len(audio) // FRAME * FRAME
        self.leftover = audio[whole:]
        frames = audio[:whole].reshape(-1, FRAME)
        if not len(frames):
            return
        for frame, prob in zip(frames, self.vad(frames), strict=True):
            self._frame(frame, float(prob))

    def _scores(self, feats: np.ndarray, first: int) -> dict[str, list[float]]:
        """Distance of each template to its best match ending at ``first`` or later."""
        out: dict[str, list[float]] = {c: [] for c in PHRASES}
        for command, template in self.templates:
            cost = sdtw(template, feats)[0][first:] if len(feats) > 2 else np.array([np.inf])
            out[command].append(round(float(cost.min()), 4))
        return out

    def _frame(self, frame: np.ndarray, prob: float) -> None:
        self.time += FRAME_S
        self.recent.append(frame)
        self.speaking = prob >= (0.35 if self.speaking else 0.5)  # as in standby
        clip = self.isolated.push(frame, self.speaking, "standby")
        if clip is not None:
            audio = np.concatenate(self.recent)[-(len(clip) + int(CONTEXT_S * SAMPLE_RATE)) :]
            feats = stream_features(audio, self.encoder)
            scores = self._scores(feats, max(0, len(audio) - len(clip)) // round(HOP_S * SAMPLE_RATE))
            speech_s = round(self.isolated.speech_s, 2)
            self.on_event({"kind": "isolated", "scores": scores, "speech_s": speech_s}, clip)
        if prob >= VOICE_PROB:
            self.last_voice = self.time
        if self.time - self.last_voice > VOICE_ACTIVE_S:
            self.stream.skip(frame)
            self.feats = self.feats[:0]
        else:
            for block in self.stream.push(frame):
                self.feats = np.concatenate([self.feats, block])[-round((CONTEXT_S + 1) / HOP_S) :]
                self._look(self._scores(self.feats, len(self.feats) - len(block)))
        if self.peak is not None and self.time - self.peak["at"] > 1.0:
            peak, self.peak = self.peak, None
            self.on_event({"kind": "stream", "scores": peak["scores"]}, self.peak_audio)

    def _look(self, scores: dict[str, list[float]]) -> None:
        score = best_of(scores)[0]
        if score < STREAM_LOOSE and (self.peak is None or score < self.peak["score"]):
            self.peak = {"score": score, "scores": scores, "at": self.time}
            self.peak_audio = np.concatenate(self.recent)[-int(2.5 * SAMPLE_RATE) :]


def find_takes(audio: np.ndarray, feats: np.ndarray) -> list[np.ndarray]:
    """The representations of each phrase said alone in ``audio``. Found as while listening
    (wake/voice.py's search by level is made for a name: it misses these shorter words)."""
    audio = np.concatenate([audio, np.zeros(SAMPLE_RATE, dtype=np.float32)])  # the last one's silence
    frames = audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME)
    isolated, speaking, takes = IsolatedUtterance(), False, []
    silence = np.ceil(isolated.options.after_s / FRAME_S) * FRAME_S
    for i, (frame, prob) in enumerate(zip(frames, StreamingVad()(frames), strict=True)):
        speaking = prob >= (0.35 if speaking else 0.5)
        if isolated.push(frame, speaking, "standby") is not None:
            end = (i + 1) * FRAME_S - silence
            start = end - isolated.speech_s
            takes.append(feats[max(0, int((start - 0.03) / HOP_S)) : int((end + 0.08) / HOP_S)])
    return takes


# --- the microphone ---------------------------------------------------------------------


def record_phrases(takes: int) -> int:
    config, encoder = load_config(), Encoder()
    encoder.load()
    FOLDER.mkdir(parents=True, exist_ok=True)
    templates, recordings = [], {}
    for command, phrase in PHRASES.items():
        input(f"\nEntrée, puis dites {takes} fois « {phrase} », une seconde de silence entre chaque.")
        recorder = Recorder(config.audio.input_device, max_duration_s=60)
        recorder.start()
        input("● Enregistrement… Entrée pour finir.")
        audio = recorder.stop()
        feats = stream_features(audio, encoder)
        found = find_takes(audio, feats)
        near = [
            min((float(sdtw(t, take)[0].min()) for t in found if t is not take), default=np.inf)
            for take in found
        ]
        kept = [t for t, d in zip(found, near, strict=True) if d < OUTLIER or takes == 1]
        print(f"  {len(found)} prise(s) trouvée(s) sur {takes}, {len(kept)} gardée(s)")
        print("  distance de chacune aux autres :", ", ".join(f"{d:.3f}" for d in near))
        if len(kept) < min(3, takes):
            print("  Trop peu : relancez l'enregistrement, en laissant bien un silence entre chaque.")
            return 1
        recordings[command] = audio
        templates += [(command, t) for t in kept]
    for command, audio in recordings.items():
        (FOLDER / f"{command}.wav").write_bytes(to_wav_bytes(audio))
        feats = stream_features(audio, encoder)
        other = min(float(sdtw(t, feats)[0].min()) for c, t in templates if c != command)
        print(f"« {PHRASES[command]} » : l'autre commande s'en approche à {other:.3f} (seuil ~{SHOWN})")
    created = time.strftime("%Y-%m-%d %H:%M")
    VoiceModel("bare", templates, SHOWN, created).save(MODEL)
    print(f"\nEnregistré dans {FOLDER}")
    return 0


def run(mode: str, count: int, wav: Path | None) -> int:
    if not MODEL.exists():
        sys.exit("Aucun enregistrement : lancez d'abord « record ».")
    model, encoder = VoiceModel.load(MODEL), Encoder()
    encoder.load()
    started = dt.datetime.now()
    session = started.strftime("%Y%m%dT%H%M%S")
    sounds = FOLDER / session
    sounds.mkdir(parents=True)
    number = 0
    asked: dict | None = None  # ``try``: the phrase asked, and whether it was recognized
    comparison: Comparison

    def note(event: dict, audio: np.ndarray | None = None) -> None:
        nonlocal number
        line = {"time": now(), "session": session, "mode": mode, "model": model.created, **event}
        if wav is not None:  # the recording's own time
            at = started + dt.timedelta(seconds=comparison.time)
            line["time"] = at.isoformat(timespec="milliseconds")
        if audio is not None:
            number += 1
            line["id"] = f"{session}-{number}"
            line["sound"] = f"{session}/{number}-{event['kind']}.wav"
            (FOLDER / line["sound"]).write_bytes(to_wav_bytes(audio))
        append(EVENTS, line)

    def on_event(event: dict, audio: np.ndarray) -> None:
        note(event, audio)
        score, command = best_of(event["scores"])
        if event["kind"] == "isolated" and score < SHOWN:
            print(f"  {now()[11:19]}  ✓ {PHRASES[command]}  ({score:.3f})", flush=True)
            if asked is not None:
                asked["heard"].append(command)
        elif score < REVIEW:
            where = "isolé" if event["kind"] == "isolated" else "dans le flux"
            print(f"  {now()[11:19]}  · proche de {PHRASES[command]}  ({score:.3f}, {where})", flush=True)

    comparison = Comparison(model, encoder, on_event)
    if wav is not None:  # a recording instead of the microphone (checks of this script)
        audio = read_wav(wav)
        for i in range(0, len(audio), 1600):
            comparison.feed(audio[i : i + 1600])
        note({"kind": "listened", "seconds": round(comparison.time, 1)})
        return 0

    blocks: queue.Queue = queue.Queue()
    to_16k = StreamResampler()
    recorder = Recorder(load_config().audio.input_device, keep_open=True)
    recorder.set_listener(lambda chunk, rate: blocks.put((chunk, rate)))
    recorder.open()
    noted = 0.0

    def listen_for(duration: float) -> None:
        nonlocal noted
        end = time.monotonic() + duration
        while (left := end - time.monotonic()) > 0:
            try:
                chunk, rate = blocks.get(timeout=left)
            except queue.Empty:
                return
            comparison.feed(to_16k(chunk, rate))
            if comparison.time - noted >= 60:
                note({"kind": "listened", "seconds": round(comparison.time - noted, 1)})
                noted = comparison.time

    try:
        if mode == "listen":
            print("Écoute en continu (aucune touche envoyée). Ctrl+C pour finir.", flush=True)
            while True:
                listen_for(3600)
        print(f"{count} phrases à dire dès qu'elles s'affichent. Ctrl+C pour finir.", flush=True)
        listen_for(3)
        phrases = (list(PHRASES) * count)[:count]
        random.shuffle(phrases)
        good = 0
        for i, command in enumerate(phrases, 1):
            print(f"\n[{i}/{count}] Dites : « {PHRASES[command]} »", flush=True)
            asked = {"heard": []}
            note({"kind": "asked", "command": command})
            listen_for(TRY_WINDOW_S)
            good += asked["heard"] == [command]
            if not asked["heard"]:
                print("  ✗ non reconnu", flush=True)
            asked = None
            listen_for(random.uniform(0.5, 2.0))
        print(f"\nReconnus : {good} sur {count} (seuil {SHOWN}). Détail : « report ».")
    except KeyboardInterrupt:
        print()
    finally:
        recorder.close()
        if comparison.time > noted:
            note({"kind": "listened", "seconds": round(comparison.time - noted, 1)})
    return 0


# --- what was really said, and the results -------------------------------------------------


def load_events() -> tuple[list[dict], float]:
    """The sounds of the current recording, each with what was really said (``truth``: a command,
    "" for something else, None: not known) and what Whisper recognized; hours listened."""
    lines = read_lines(EVENTS)
    created = VoiceModel.load(MODEL).created if MODEL.exists() else None
    lines = [e for e in lines if e.get("model") == created]
    labels = {e["id"]: e["said"] for e in read_lines(LABELS)}
    asked = [(seconds(e["time"]), e["command"]) for e in lines if e["kind"] == "asked"]
    whisper = [
        (seconds(e["time"]), e.get("command"), e.get("heard"))
        for e in read_lines(state_dir() / "wake.jsonl")
        if e.get("kind") == "bare"
    ]
    events = [e for e in lines if e["kind"] in ("isolated", "stream")]
    alone = [e for e in events if e["kind"] == "isolated"]
    for e in events:
        at = e["seconds"] = seconds(e["time"])
        e["score"], e["command"] = best_of(e["scores"])
        near = min(
            (w for w in whisper if e["kind"] == "isolated" and -0.5 <= w[0] - at <= 2.5),
            key=lambda w: abs(w[0] - at),
            default=None,
        )
        e["whisper"], e["heard"], e["examined"] = (near[1], near[2], True) if near else (None, None, False)
        e["truth"] = labels.get(e["id"])
        if e["truth"] is None and e["mode"] == "try":
            e["truth"] = next((c for t, c in asked if 0 <= at - t <= TRY_WINDOW_S + 0.5), None)
    for e in events:  # the same words, found both ways, are one
        e["also_alone"] = e["kind"] == "stream" and any(
            abs(a["seconds"] - e["seconds"]) < SAME_S for a in alone
        )
    return events, sum(e["seconds"] for e in lines if e["kind"] == "listened") / 3600


def doubtful(e: dict) -> bool:
    return not e["also_alone"] and (e["score"] < REVIEW or e["whisper"] is not None)


def review() -> int:
    events, _ = load_events()
    todo = [e for e in events if e["truth"] is None and doubtful(e)]
    print(f"{len(todo)} son(s) à écouter.")
    print("h : plus haut, b : plus bas, n : autre chose, r : réécouter, q : quitter")
    answers = {"h": "pageup", "b": "pagedown", "n": ""}
    for i, e in enumerate(todo, 1):  # (the methods' opinions are not shown: they would influence)
        answer = "r"
        while answer == "r":
            subprocess.run(["pw-play", str(FOLDER / e["sound"])], check=False)
            answer = input(f"[{i}/{len(todo)}] {e['time'][5:19]} ? ").strip().lower()
            if answer not in (*answers, "q"):
                answer = "r"
        if answer == "q":
            break
        append(LABELS, {"id": e["id"], "said": answers[answer]})
    return 0


def subsets(events: list[dict]) -> list[tuple[str, list[int]]]:
    """Template numbers to compare: each take alone (averaged), the first 3, all of them."""
    n = min(len(v) for e in events for v in e["scores"].values())
    out = [(f"1 prise (moyenne des {n})", [[i] for i in range(n)])]
    if n > 3:
        out.append(("3 prises", [[0, 1, 2]]))
    return [*out, ("toutes les prises", [None])]


def report() -> int:
    events, hours = load_events()
    if not events:
        sys.exit("Rien à compter : lancez « try » ou « listen ».")
    waiting = sum(e["truth"] is None and doubtful(e) for e in events)
    alone = [e for e in events if e["kind"] == "isolated"]
    said = [e for e in alone if e["truth"]]
    asked = [e for e in read_lines(EVENTS) if e["kind"] == "asked" and e["model"] == events[0]["model"]]
    print(f"{hours:.2f} h écoutées, {len(alone)} énoncés courts isolés, dont {len(said)} vraies commandes")
    if waiting:
        print(f"⚠ {waiting} son(s) douteux pas encore écoutés (« review »), comptés comme fausses alarmes.")
    unheard = sum(
        not any(0 <= e["seconds"] - seconds(a["time"]) <= TRY_WINDOW_S + 0.5 for e in alone) for a in asked
    )
    print(f"Phrases demandées par « try » : {len(asked)}, dont {unheard} sans énoncé isolé trouvé\n")
    examined = [e for e in said if e["examined"]]
    right = sum(e["whisper"] == e["truth"] for e in examined)
    wrong = sum(e["whisper"] is not None and e["whisper"] != (e["truth"] or "") for e in alone)
    print(f"Whisper (l'application) : {right}/{len(examined)} reconnues, {wrong} fausse(s) alarme(s)")
    common = [e for e in examined if e["score"] < SHOWN and e["command"] == e["truth"]]
    print(f"Gabarits sur ces mêmes énoncés, seuil {SHOWN} : {len(common)}/{len(examined)}\n")
    flow = [e for e in events if e["kind"] == "stream" and not e["also_alone"] and not e["truth"]]
    for title, choices in subsets(events):
        print(f"{title}\n  seuil   reconnues   mauvaise commande   fausses alarmes : isolés   + dans le flux")
        for threshold in THRESHOLDS:
            hit = swapped = false = in_flow = 0
            for choice in choices:
                for group in (alone, flow):
                    for e in group:
                        scores = e["scores"]
                        if choice is not None:
                            scores = {c: [v[i] for i in choice] for c, v in scores.items()}
                        score, command = best_of(scores)
                        if score >= threshold:
                            continue
                        if group is flow:
                            in_flow += 1
                        elif not e["truth"]:
                            false += 1
                        elif command == e["truth"]:
                            hit += 1
                        else:
                            swapped += 1
            k = len(choices)
            print(
                f"  {threshold:.2f}   {hit / k:5.1f}/{len(said):<5} {swapped / k:12.1f} {false / k:25.1f}"
                f" {in_flow / k:18.1f}"
            )
        print()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("record", "try", "listen", "review", "report"))
    parser.add_argument("-n", type=int, default=20, help="phrases asked by try (default: 20)")
    parser.add_argument("--takes", type=int, default=5, help="times each phrase is said (record)")
    parser.add_argument("--wav", type=Path, help="listen to a 16 kHz recording, not the microphone")
    args = parser.parse_args()
    if args.action == "record":
        return record_phrases(args.takes)
    if args.action in ("try", "listen"):
        return run(args.action, args.n, args.wav if args.action == "listen" else None)
    return review() if args.action == "review" else report()


if __name__ == "__main__":
    sys.exit(main())
