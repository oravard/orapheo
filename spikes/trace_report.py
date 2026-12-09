"""The recorded streaming dictations (``[dictation] record_streams``, dictation/trace.py): what
was typed, and for each piece, how sure Whisper and Silero were. To find the hallucinations
(coughs, « hmm », noises typed as words) and what sets them apart from real speech.

Without ``--scores``: the pieces typed, numbered, read from the recordings (instant).
With ``--scores``: each dictation is replayed through the real streaming dictation (same
audio, same Silero probabilities, Whisper on this computer, the user's settings); for each
piece typed: Whisper's lowest word probability and mean, the segment's ``no_speech_prob``,
``avg_logprob`` and ``compression_ratio``, the temperature used, Silero's mean probability
and the loudness (dBFS) over the piece's words. The replay must type the same text: a
difference is flagged.

Usage:
    uv run python spikes/trace_report.py                 # every recording
    uv run python spikes/trace_report.py --last 3 --scores
    uv run python spikes/trace_report.py --only 20261208-1012 --scores --json out.json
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
from aivoicecontrol.dictation.service import make_formatter  # noqa: E402
from aivoicecontrol.dictation.stream import DictationEnd, StreamingDictation, StreamOptions  # noqa: E402
from aivoicecontrol.dictation.trace import default_dir  # noqa: E402
from aivoicecontrol.i18n import get_rules  # noqa: E402
from aivoicecontrol.wake.vad import FRAME  # noqa: E402


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def type_text(self, text: str) -> None:
        self.text += text

    def delete_backward(self, count: int) -> None:
        self.text = self.text[: len(self.text) - count]


def load_events(folder: Path) -> list[dict]:
    path = folder / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def recordings(base: Path, only: list[str] | None, last: int | None) -> list[Path]:
    folders = sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
    if only:
        folders = [f for f in folders if any(f.name.startswith(o) for o in only)]
    return folders[-last:] if last else folders


def shown(text: str) -> str:
    return text.replace("\n", " ⏎ ").strip()


def clock(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


class ScoringEngine:
    """The dictation's engine, keeping each pass's segments with their scores."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.last: list = []

    def __call__(self, audio: np.ndarray, prompt: str | None):
        self.last = self.engine.stream_segments(audio, prompt)
        return [(w.word, w.start, w.end) for seg in self.last for w in seg.words or []]


def replay(folder: Path, engine: ScoringEngine, config) -> tuple[list[dict], list[str]]:
    """The pieces typed again, each with its scores; the end reasons."""
    audio = read_wav(folder / "audio.wav")
    probs = np.load(folder / "probs.npy").astype(np.float32)
    frames = audio[: len(probs) * FRAME].reshape(-1, FRAME)
    pieces: list[dict] = []
    ends: list[str] = []
    buf = {"start": 0.0, "segments": []}

    dictation: StreamingDictation

    def on_typed(piece) -> None:
        pieces.append({"t": dictation._time, "text": piece.text, "raw": piece.raw, **scores(piece.raw)})

    def scores(raw: str) -> dict:
        """The words of the last pass making ``raw``, found from its end (the pending words)."""
        # Matched on the text put back together: « d'arrivée » is two of Whisper's words
        words = [(w, seg) for seg in engine.last for w in seg.words or []]
        text, spans = "", []
        for w, _ in words:
            spans.append((len(text), len(text) + len(w.word)))
            text += w.word
        at = text.rfind(raw.strip())
        if not raw.strip() or at < 0:
            return {"found": False}
        stop = at + len(raw.strip())
        chosen = [wd for wd, (a, b) in zip(words, spans, strict=True) if a < stop and b > at]
        if not chosen:
            return {"found": False}
        segs = {id(seg): seg for _, seg in chosen}.values()
        start = buf["start"] + chosen[0][0].start
        end = buf["start"] + chosen[-1][0].end
        a, b = round(start * SAMPLE_RATE), max(round(end * SAMPLE_RATE), round(start * SAMPLE_RATE) + 1)
        span = audio[a:b]
        fa, fb = int(start / (FRAME / SAMPLE_RATE)), int(end / (FRAME / SAMPLE_RATE)) + 1
        word_probs = [w.probability for w, _ in chosen]
        return {
            "found": True,
            "start": round(start, 2),
            "end": round(end, 2),
            "p_min": round(min(word_probs), 3),
            "p_mean": round(float(np.mean(word_probs)), 3),
            "no_speech": round(max(s.no_speech_prob for s in segs), 3),
            "logprob": round(min(s.avg_logprob for s in segs), 3),
            "compression": round(max(s.compression_ratio for s in segs), 2),
            "temperature": max(s.temperature for s in segs),
            "silero": round(float(probs[fa:fb].mean()), 3) if fb > fa else None,
            "dbfs": round(float(20 * np.log10(np.sqrt(np.mean(span**2)) + 1e-9)), 1),
        }

    dictation = StreamingDictation(
        engine,
        make_formatter(config),
        Screen(),
        get_rules(config.language),
        config.wake.name,
        on_typed=on_typed,
        on_end=lambda reason: ends.append(reason.value),
        options=StreamOptions(idle_s=config.wake.dictation_idle_s),
    )
    original_run = dictation._run

    def run(upto: float, kind: str):
        buf["start"] = dictation._buf_start
        return original_run(upto, kind)

    dictation._run = run
    for frame, prob in zip(frames, probs, strict=True):
        if dictation.done:
            break
        dictation.feed(frame, float(prob))
    if not dictation.done:
        reason = next((e["reason"] for e in load_events(folder) if e["event"] == "end"), "stopped")
        dictation.finish(DictationEnd(reason))
    return pieces, ends


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dir", type=Path, default=default_dir())
    parser.add_argument("--only", nargs="*", help="recordings whose name starts with this")
    parser.add_argument("--last", type=int, help="only the last N recordings")
    parser.add_argument("--scores", action="store_true", help="replay through Whisper (GPU) for the scores")
    parser.add_argument("--json", type=Path, help="write the pieces and their scores to this file")
    args = parser.parse_args()

    folders = recordings(args.dir, args.only, args.last)
    if not folders:
        print(f"Aucun enregistrement dans {args.dir}")
        return 1
    config = load_config()
    engine = None
    if args.scores:
        from aivoicecontrol.stt.local import FasterWhisperEngine

        engine = ScoringEngine(FasterWhisperEngine(config.stt.model, language=config.language))
        engine.engine.load()
    report = []
    for folder in folders:
        events = load_events(folder)
        start = next((e for e in events if e["event"] == "start"), {})
        end = next((e for e in events if e["event"] == "end"), {})
        typed = [e for e in events if e["event"] == "typed"]
        what = f"{start.get('mode', '?')}, {clock(end.get('t', 0.0))}, fin : {end.get('reason', '?')}"
        print(f"\n== {folder.name}  ({what})")
        if engine is None:
            for i, e in enumerate(typed, 1):
                print(f"  {i:3}. [{clock(e['t'])}] {shown(e['text']) or '(' + e['message'] + ')'}")
            report.append({"recording": folder.name, "pieces": typed})
            continue
        pieces, ends = replay(folder, engine, config)
        if [p["text"] for p in pieces] != [e["text"] for e in typed]:
            print("  ! le rejeu ne tape pas exactement la même chose que la dictée enregistrée")
        for i, p in enumerate(pieces, 1):
            if p.get("found"):
                s = (
                    f"p {p['p_min']:.2f}/{p['p_mean']:.2f}  nospeech {p['no_speech']:.2f}  "
                    f"logprob {p['logprob']:.2f}  compr {p['compression']:.1f}  T {p['temperature']}  "
                    f"silero {p['silero']}  {p['dbfs']} dB"
                )
            else:
                s = "(mots non retrouvés)"
            print(f"  {i:3}. [{clock(p['t'])}] {shown(p['text'])}\n       {s}")
        report.append({"recording": folder.name, "pieces": pieces, "ends": ends})
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
