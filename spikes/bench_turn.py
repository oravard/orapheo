"""Spike 4.2 — the end of a hands-free request: silence, text, intonation (Smart Turn).

Each recorded request (tests/corpus/*.json items with a ``command``, turn.json included, plus a few dictated
sentences with long pauses) is replayed through streaming Silero, 32 ms at a time, as the
standby listener does. At every pause (speech followed by 0.2 s of silence) three cues are
computed on the audio heard so far:

- **intonation**: Smart Turn v3 (Pipecat, BSD-2, ONNX on the processor), probability that the
  speaker has finished;
- **text**: the transcription so far (Whisper, as for a request) ends with a word that cannot end
  a sentence (« euh », « de », « pour », « que »…) or with « … »;
- **natural ending**: the transcription ends with « s'il te plaît », « merci », « vas-y ».

Several policies then turn the cues into the silence needed before sending; for each, the
pauses it would have cut (premature sends: speech followed) and the delay after the true end.

Usage:
    uv run python spikes/bench_turn.py [--model PATH.onnx] [--only ID_PREFIX ...]
        [--out spikes/results/turn.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav  # noqa: E402
from aivoicecontrol.stt.local import FasterWhisperEngine  # noqa: E402
from aivoicecontrol.wake.vad import FRAME, StreamingVad  # noqa: E402

AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"
FRAME_S = FRAME / SAMPLE_RATE
PAUSE_EVAL_S = 0.2  # a pause is evaluated after this much silence (as Pipecat does)
PROMPTS = {"ctx": "Jason, ouvre le dossier Documents.", "name": "Jason,", "none": None}
NAME_ALONE_S = 1.5  # speech before a pause this short: the name alone (handled by standby)
WAIT_AFTER_NAME_S = 6.0
N_TURN = 8 * SAMPLE_RATE  # Smart Turn looks at the last 8 seconds

NATURAL_ENDS = ["s'il te plaît", "s'il vous plaît", "merci", "vas-y", "vas y"]

# Recordings used, beside the items with a ``command``: dictated sentences with long pauses.
EXTRA = {"pause-01", "hes-01"}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().replace("’", "'"))
    return "".join(c for c in text if not unicodedata.combining(c))


# Words after which a French sentence cannot end (articles, prepositions, conjunctions,
# possessives, fillers...).
INCOMPLETE = {
    fold(w)
    for w in """euh heu hum bah ben et ou mais donc or ni car puis alors que qu qui quoi dont de d du des
    le la l les un une au aux à a pour par avec sans sur sous dans en chez vers entre contre
    mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs ce cet cette ces quel quelle
    quels quelles si comme quand lorsque parce puisque afin très plus moins tout toute tous
    toutes est c j je tu il elle on nous vous ils elles me te se lui y""".split()  # noqa: SIM905
}


def words_of(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z]+", fold(text)) if w]


def text_incomplete(text: str) -> bool:
    stripped = text.strip()
    if stripped.endswith(("…", "...", ",")):  # Whisper's « , » at the end: more is coming
        return True
    words = words_of(stripped)
    return bool(words) and words[-1] in INCOMPLETE


def natural_end(text: str) -> bool:
    folded = " ".join(words_of(text))
    return any(folded.endswith(" ".join(words_of(n))) for n in NATURAL_ENDS)


class SmartTurn:
    def __init__(self, path: Path) -> None:
        import onnxruntime as ort
        from faster_whisper.feature_extractor import FeatureExtractor

        so = ort.SessionOptions()
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.inter_op_num_threads = 1
        so.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=so,
                                            providers=["CPUExecutionProvider"])  # fmt: skip
        self.fe = FeatureExtractor(feature_size=80, chunk_length=8)

    def __call__(self, audio: np.ndarray) -> float:
        audio = np.asarray(audio, dtype=np.float32)[-N_TURN:]
        audio = np.pad(audio, (N_TURN - len(audio), 0))
        audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
        features = self.fe(audio, padding=0)[None].astype(np.float32)
        return float(self.session.run(None, {"input_features": features})[0].reshape(-1)[0])


@dataclass
class Pause:
    start_s: float  # end of speech
    length_s: float  # silence until speech resumes (inf: the true end)
    turn: float  # Smart Turn probability (finished)
    text: str
    incomplete: bool
    natural: bool
    turn_ms: float
    stt_s: float


@dataclass
class Item:
    id: str
    take: int
    read: str
    duration_s: float
    end_s: float  # end of the last speech
    start_s: float  # start of the first speech
    pauses: list[Pause] = field(default_factory=list)


def speech_pauses(audio: np.ndarray, vad: StreamingVad):
    """(start, length) of every silence after speech, as the listener's hysteresis sees it;
    the end of the last speech; the start of the first."""
    vad.reset()
    frames = audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME)
    probs = vad(frames)
    speaking, last_speech, silence_from, first = False, None, None, None
    pauses: list[tuple[float, float]] = []
    for i, p in enumerate(probs):
        t = i * FRAME_S
        speaking = p >= (0.35 if speaking else 0.5)
        if speaking:
            if silence_from is not None and last_speech is not None:
                pauses.append((silence_from, t - silence_from))
            silence_from, last_speech = None, t + FRAME_S
            first = t if first is None else first
        elif last_speech is not None and silence_from is None:
            silence_from = t
    if silence_from is not None:
        pauses.append((silence_from, float("inf")))
    return pauses, last_speech or 0.0, first or 0.0


# --- policies: silence needed before sending, from a pause's cues ------------------------


def fixed(s: float):
    return lambda p: s


def text_only(short: float, long: float):
    return lambda p: 0.3 if p.natural else (long if p.incomplete else short)


def turn_only(short: float, long: float, thr: float = 0.5):
    return lambda p: long if p.turn < thr else short


def both(short: float, long: float, thr: float = 0.5):
    """Incomplete for either cue: the long silence; natural ending: at once."""
    return lambda p: 0.3 if p.natural else (long if p.incomplete or p.turn < thr else short)


def graded(short: float, mid: float, long: float, thr: float = 0.5):
    """Both cues agree it is finished: short; one doubts: mid; both: long."""

    def need(p: Pause) -> float:
        if p.natural:
            return 0.3
        doubts = int(p.incomplete) + int(p.turn < thr)
        return (short, mid, long)[doubts]

    return need


POLICIES = {
    "silence 1.5 s (actuel)": fixed(1.5),
    "silence 1.0 s": fixed(1.0),
    "silence 3.0 s": fixed(3.0),
    "texte 1/5 s": text_only(1.0, 5.0),
    "Smart Turn 1/5 s": turn_only(1.0, 5.0),
    "texte + Smart Turn 1/5 s": both(1.0, 5.0),
    "texte + Smart Turn 1/4 s": both(1.0, 4.0),
    "gradué 1/3/5 s": graded(1.0, 3.0, 5.0),
    "gradué 0.8/2.5/5 s": graded(0.8, 2.5, 5.0),
    "gradué 1/2.5/5 s": graded(1.0, 2.5, 5.0),
    "gradué 1/3/5 s, seuil 0.3": graded(1.0, 3.0, 5.0, thr=0.3),
}


def apply(policy, item: Item, recover_s: float = 0.0) -> tuple[str, float, int]:
    """("ok", delay after the true end) or ("early", time cut before the true end), and the
    sends caught back: speech resumed within ``recover_s`` of sending (the request is
    cancelled and sent again, completed)."""
    recovered = 0
    for i, p in enumerate(item.pauses):
        # The name alone, before a pause: standby waits for the request (wait_after_name_s).
        alone = len(words_of(p.text)) <= 1 and all(q.length_s < 0.7 for q in item.pauses[:i])
        need = WAIT_AFTER_NAME_S if alone else policy(p)
        if p.length_s >= need:
            if p.length_s == float("inf"):
                return "ok", p.start_s + need - item.end_s, recovered
            if p.length_s - need <= recover_s:
                recovered += 1
                continue
            return "early", item.end_s - (p.start_s + need), recovered
    return "never", 0.0, recovered


def load_items(only: list[str]) -> list[dict]:
    items = []
    for name in ("wake.json", "wake_far.json", "sentences.json", "turn.json"):
        for it in json.loads((ROOT / "tests" / "corpus" / name).read_text())["items"]:
            if (it.get("command") or it["id"] in EXTRA) and not it["id"].endswith("-dict"):
                items.append(it)
    if only:
        items = [it for it in items if any(it["id"].startswith(o) for o in only)]
    return items


def report(results: list[Item], recover: float) -> dict:
    summary = {}
    print("\n\n=== Politiques ===")
    for name, policy in POLICIES.items():
        outcomes = [(it, *apply(policy, it, recover)) for it in results]
        early = [f"{it.id}#{it.take}" for it, kind, _, _ in outcomes if kind == "early"]
        delays = [d for _, kind, d, _ in outcomes if kind == "ok"] or [float("nan")]
        summary[name] = {"early": early, "mean_delay_s": round(float(np.mean(delays)), 2),
                         "max_delay_s": round(float(np.max(delays)), 2)}  # fmt: skip
        caught = sum(r for *_, r in outcomes)
        print(
            f"{name:28s} rattrapés {caught:2d} trop tôt {len(early):2d}/{len(outcomes)}  délai moyen "
            f"{np.mean(delays):.2f} s  max {np.max(delays):.2f} s  {' '.join(early)}"
        )

    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True, help="smart-turn-v3.x-cpu.onnx")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--prompt", choices=PROMPTS, default="ctx")
    ap.add_argument("--reuse", type=Path, help="results of an earlier run: policies only")
    ap.add_argument("--recover", type=float, default=0.0, help="catch-back window (s)")
    ap.add_argument("--out", type=Path, help="default: spikes/results/turn_PROMPT.json")
    args = ap.parse_args()
    args.out = args.out or ROOT / "spikes" / "results" / f"turn_{args.prompt}.json"

    if args.reuse:
        results = []
        for d in json.loads(args.reuse.read_text())["items"]:
            pauses = [Pause(**{**q, "length_s": float(q["length_s"])}) for q in d.pop("pauses")]
            for q in pauses:
                q.incomplete, q.natural = text_incomplete(q.text), natural_end(q.text)
            results.append(Item(**d, pauses=pauses))
        report(results, args.recover)
        return

    vad = StreamingVad()
    turn = SmartTurn(args.model)
    engine = FasterWhisperEngine("large-v3-turbo", device="auto")
    engine.load()

    results: list[Item] = []
    for it in load_items(args.only):
        for path in sorted(AUDIO_DIR.glob(f"{it['id']}_take*.wav")):
            audio = np.concatenate([read_wav(path), np.zeros(8 * SAMPLE_RATE, np.float32)])
            pauses, end_s, start_s = speech_pauses(audio, vad)
            item = Item(it["id"], int(path.stem.rsplit("take", 1)[1]), it.get("read", ""),
                        round(len(audio) / SAMPLE_RATE - 8, 2), round(end_s, 2),
                        round(start_s, 2))  # fmt: skip
            for start, length in pauses:
                if length < PAUSE_EVAL_S:
                    continue
                heard = audio[: int((start + PAUSE_EVAL_S) * SAMPLE_RATE)]
                t0 = time.perf_counter()
                prob = turn(heard)
                turn_ms = (time.perf_counter() - t0) * 1000
                t0 = time.perf_counter()
                segments, _ = engine._model.transcribe(
                    heard, language="fr", beam_size=5, vad_filter=False,
                    condition_on_previous_text=False, initial_prompt=PROMPTS[args.prompt],
                )  # fmt: skip
                text = " ".join(s.text.strip() for s in segments).strip()
                stt_s = time.perf_counter() - t0
                item.pauses.append(Pause(round(start, 2), round(length, 2), round(prob, 3), text,
                                         text_incomplete(text), natural_end(text),
                                         round(turn_ms, 1), round(stt_s, 2)))  # fmt: skip
            results.append(item)
            print(f"\n{item.id} take {item.take} — fin de la parole à {item.end_s:.2f} s")
            for p in item.pauses:
                mark = "FIN " if p.length_s == float("inf") else f"{p.length_s:4.1f}s"
                cues = ("inachevé " if p.incomplete else "") + ("fin naturelle" if p.natural else "")
                print(f"  {p.start_s:6.2f}s pause {mark} turn={p.turn:.2f} stt={p.stt_s:.2f}s "
                      f"« {p.text} » {cues}")  # fmt: skip

    turn_times = [p.turn_ms for it in results for p in it.pauses]
    print(f"\nSmart Turn : {np.median(turn_times):.0f} ms médian, {np.max(turn_times):.0f} ms max")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    summary = report(results, args.recover)
    args.out.write_text(json.dumps({"items": [asdict(r) for r in results], "policies": summary},
                                   ensure_ascii=False, indent=1, default=str))  # fmt: skip


if __name__ == "__main__":
    main()
