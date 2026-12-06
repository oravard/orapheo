"""Spike 4.4 — the assistant's name found by comparison with the user's own takes.

Query by example: the user says the name a few times at several distances from the microphone
(tests/corpus/wake_tune.json, items ``tune-*``); a speech representation of each take becomes a
template, and the audio stream is compared with every template by subsequence DTW (a template
may match anywhere, at 0.5x to 2x its speed). The name is heard where the mean distance along
the best path falls under a threshold.

Representations compared (all on the processor):

- ``mfcc``: log-mel coefficients (faster-whisper's spectrogram), no model at all;
- ``oww``: Google's speech_embedding as re-implemented by openWakeWord (melspectrogram.onnx,
  embedding_model.onnx; licence of these two files unclear: reference only);
- ``wavlm-L<n>``: WavLM base plus (MIT), hidden layer n (needs ``transformers``);
- ``whisper-<size>-L<n>``: Whisper's encoder (MIT), hidden layer n (needs ``transformers``).

Reference: the current standby (Silero + Whisper, the name at the start of an utterance),
replayed on the same recordings (``--baseline``).

Labels: where the name is said, from Whisper's word timestamps (cached in
spikes/results/wake_match_labels.json).

Usage:
    uv run python spikes/bench_wake_match.py --labels           # once (GPU)
    uv run python spikes/bench_wake_match.py --baseline
    uv run --with transformers python spikes/bench_wake_match.py --features mfcc oww wavlm-L6
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav  # noqa: E402

CORPORA = {
    "tune": ROOT / "tests" / "corpus" / "wake_tune.json",
    "far": ROOT / "tests" / "corpus" / "wake_far.json",
    "old": ROOT / "tests" / "corpus" / "wake.json",
}
AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"
RESULTS = ROOT / "spikes" / "results"
LABELS = RESULTS / "wake_match_labels.json"
CACHE = Path("/tmp/claude-1000/-home-ravard-workspace-AIVoiceControl/12005c48-0fea-427c-a622-54bc5f4a8c40/scratchpad/wake_match")
OWW_DIR = CACHE.parent / "oww"
POSITIONS = ("near", "usual", "far")
LABEL_PROMPT = "Jason, ouvre le dossier Documents."


# --- corpus and labels ------------------------------------------------------------------


@dataclass
class Rec:
    key: str  # file stem
    corpus: str
    item: dict
    take: int
    audio: np.ndarray = field(repr=False)
    names: list[tuple[float, float]] = field(default_factory=list)  # name said, (start, end) s
    wake: bool = False  # the names should wake the assistant (False: real Jason or none)

    @property
    def duration(self) -> float:
        return len(self.audio) / SAMPLE_RATE

    @property
    def position(self) -> str | None:
        m = re.match(r"(?:tune|t)-(near|usual|far)", self.key)
        return m.group(1) if m else None


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if c.isalpha())


def is_name(word: str) -> bool:
    w = fold(word)
    return len(w) >= 4 and difflib.SequenceMatcher(None, w, "jason").ratio() >= 0.8


# Names Whisper did not write (checked by ear): (start, end) in seconds.
MANUAL = {
    "t-usual-quick_take2": [(0.71, 1.15)],  # « Jésus ne fait pas ça »
    "wake-jason-fr-dict_take2": [(4.7, 5.3)],  # « matin.jason » glued, placed 1.5 s early
}


def energy_segments(audio: np.ndarray, *, above_db: float = 10.0, bridge_s: float = 0.25) -> list[tuple[float, float]]:
    """Words said alone (the tuning takes): louder than the room's floor, 0.25 s gaps bridged.
    Whisper's word timestamps drift by up to 1.5 s on a repeated word."""
    hop = 0.01
    n = int(hop * SAMPLE_RATE)
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    db = 10 * np.log10((frames**2).mean(1) + 1e-12)
    on = db > np.percentile(db, 10) + above_db
    segs, i = [], 0
    while i < len(on):
        if not on[i]:
            i += 1
            continue
        j = i
        while j < len(on) and on[j : j + round(bridge_s / hop)].any():
            j += 1
        if (j - i) * hop >= 0.2:
            segs.append((round(i * hop, 2), round(j * hop + 0.12, 2)))  # the quieter « -son »
        i = j
    return segs


def wanted(corpus: str, item: dict) -> bool:
    if corpus == "old":  # other microphone: the Jason items and the negatives
        return ("jason" in item["id"] and item["wake"]) or not item["wake"]
    return True


def load_recs() -> list[Rec]:
    recs = []
    for corpus, path in CORPORA.items():
        for item in json.loads(path.read_text(encoding="utf-8"))["items"]:
            if not wanted(corpus, item):
                continue
            for take in (1, 2):
                f = AUDIO_DIR / f"{item['id']}_take{take}.wav"
                if f.exists():
                    recs.append(Rec(f.stem, corpus, item, take, read_wav(f)))
    return recs


def speech_onsets(audio: np.ndarray) -> list[float]:
    """Speech starts, Silero with a low threshold (far takes peak under 0.5; the room's level
    and the Enter key's click fool an energy rule)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    found = get_speech_timestamps(audio, VadOptions(threshold=0.25, min_speech_duration_ms=150, min_silence_duration_ms=150, speech_pad_ms=0))
    return [round(t["start"] / SAMPLE_RATE, 2) for t in found]


def snap(names: list[tuple[float, float]], words, audio: np.ndarray) -> list[tuple[float, float]]:
    """Whisper's word bounds drift (turbo: up to 1.2 s late): a name at the start of the text
    starts with the speech; another one starts at the nearest speech onset within 0.6 s."""
    onsets = speech_onsets(audio)
    out = []
    for k, (s, e) in enumerate(names):
        length = min(max(e - s, 0.45), 0.7)
        first = k == 0 and words and is_name(words[0].word)
        near = [o for o in onsets if abs(o - s) <= 0.8]
        if first and onsets:
            s = onsets[0]
        elif near:
            s = min(near, key=lambda o: abs(o - s))
        out.append((round(s, 2), round(s + length, 2)))
    return out


def make_labels(recs: list[Rec]) -> dict:
    from aivoicecontrol.stt.cuda_libs import preload_nvidia_libs

    preload_nvidia_libs()
    from faster_whisper import WhisperModel

    model = WhisperModel("small", device="cuda", compute_type="float16", local_files_only=True)
    labels = {}
    for r in recs:
        segments, _ = model.transcribe(
            r.audio, language="fr", beam_size=5, vad_filter=False, word_timestamps=True,
            condition_on_previous_text=False, initial_prompt=LABEL_PROMPT,
        )  # fmt: skip
        words = [w for s in segments for w in (s.words or [])]
        names = [(w.start, w.end) for w in words if is_name(w.word)]
        names = snap(names, words, r.audio)
        if r.key.startswith("tune-"):
            names = energy_segments(r.audio)
        names = MANUAL.get(r.key, names)
        if not names and r.item["wake"] and r.item.get("names", 1) == 1:  # « J'ai zoné »: the name, misheard
            onsets = speech_onsets(r.audio)
            names = [(onsets[0], round(onsets[0] + 0.55, 2))] if onsets else []
        text = "".join(w.word for w in words).strip()
        labels[r.key] = {"names": names, "text": text}
        expected = r.item.get("names", 1 if r.item["wake"] else None)
        flag = "" if expected is None or expected == len(names) else f"   <-- {expected} attendu(s)"
        print(f"{r.key:28s} {len(names)} prénom(s){flag}  {text[:90]}")
    LABELS.write_text(json.dumps(labels, ensure_ascii=False, indent=1), encoding="utf-8")
    return labels


def attach_labels(recs: list[Rec]) -> None:
    labels = json.loads(LABELS.read_text(encoding="utf-8"))
    for r in recs:
        r.names = [tuple(n) for n in labels[r.key]["names"]]
        r.wake = bool(r.item["wake"])
        if not r.wake and r.names and "jason" not in r.item["read"].lower():
            print(f"  ! {r.key}: prénom lu par Whisper dans un négatif, ignoré : {labels[r.key]['text']}")
            r.names = []


# --- reference: the current standby -----------------------------------------------------


def baseline(recs: list[Rec]) -> None:
    from aivoicecontrol.i18n import get_rules
    from aivoicecontrol.stt.local import FasterWhisperEngine
    from aivoicecontrol.wake.listener import WakeEvent, WakeListener
    from aivoicecontrol.wake.names import name_prompt
    from aivoicecontrol.wake.vad import StreamingVad

    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    prompt = name_prompt("Jason", get_rules("fr").command_style or None)
    vad = StreamingVad()
    found = missed = false = 0
    for r in recs:
        wakes: list[float] = []
        listener: WakeListener

        def on_event(event, audio, wakes=wakes):
            if event is WakeEvent.WAKE:
                wakes.append(listener._time)
                listener.reset()  # every name counts as a fresh start

        vad.reset()
        listener = WakeListener(
            "Jason", lambda a: engine.transcribe(a, prompt=prompt, beam_size=1), on_event, vad=vad
        )
        step = int(0.1 * SAMPLE_RATE)
        tail = np.zeros(int(2.0 * SAMPLE_RATE), dtype=np.float32)
        audio = np.concatenate([r.audio, tail])
        for i in range(0, len(audio), step):
            listener.feed(audio[i : i + step])
        targets = r.names if r.wake else []
        hit = [any(s - 0.3 <= w <= e + 4.0 for w in wakes) for s, e in targets]
        fa = [w for w in wakes if not any(s - 0.3 <= w <= e + 4.0 for s, e in r.names)]
        if r.key.startswith("tune-"):
            continue  # names in a row: the standby waits for the request after the first one
        found += sum(hit)
        missed += len(hit) - sum(hit)
        false += len(fa)
        if not all(hit) or fa:
            print(f"  {r.key:28s} prénoms {sum(hit)}/{len(hit)}  faux réveils {len(fa)}")
    print(f"Veille actuelle : {found}/{found + missed} prénoms, {false} faux réveils")


# --- representations --------------------------------------------------------------------


class Features:
    """Frames of a representation over a whole recording: (array [T, D], seconds per frame,
    time of the end of frame 0)."""

    name: str

    def __call__(self, audio: np.ndarray) -> tuple[np.ndarray, float, float]:
        raise NotImplementedError


class Mfcc(Features):
    name = "mfcc"

    def __init__(self) -> None:
        from faster_whisper.feature_extractor import FeatureExtractor
        from scipy.fft import dct

        self.fe = FeatureExtractor(feature_size=80)
        self.dct = dct

    def __call__(self, audio):
        mel = self.fe(audio, padding=0)  # [80, T], 10 ms
        c = self.dct(mel, type=2, axis=0, norm="ortho")[1:21].T  # [T, 20]
        # Sliding mean removal (3 s), as a stream would do: channel and distance effects.
        k = 300
        csum = np.cumsum(np.vstack([np.zeros((1, c.shape[1])), c]), axis=0)
        idx = np.arange(len(c))
        lo = np.maximum(0, idx - k)
        mean = (csum[idx + 1] - csum[lo]) / (idx + 1 - lo)[:, None]
        return (c - mean).astype(np.float32), 0.01, 0.01


class Oww(Features):
    name = "oww"

    def __init__(self) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self.mel = ort.InferenceSession(str(OWW_DIR / "melspectrogram.onnx"), opts, providers=["CPUExecutionProvider"])
        self.emb = ort.InferenceSession(str(OWW_DIR / "embedding_model.onnx"), opts, providers=["CPUExecutionProvider"])

    def __call__(self, audio):
        x = (audio * 32767).astype(np.float32)[None, :]  # the model expects 16-bit levels
        mel = self.mel.run(None, {"input": x})[0].squeeze() / 10 + 2  # [T, 32], 10 ms
        n = (len(mel) - 76) // 8 + 1
        windows = np.stack([mel[8 * k : 8 * k + 76] for k in range(n)])[..., None].astype(np.float32)
        out = np.concatenate([self.emb.run(None, {"input_1": windows[i : i + 256]})[0] for i in range(0, n, 256)])
        return out.reshape(n, 96), 0.08, 0.76


class Hidden(Features):
    """A hidden layer of a transformers model, computed by windows with context."""

    def __init__(self, kind: str, layer: int, size: str = "base") -> None:
        import torch

        torch.set_num_threads(4)
        self.torch, self.kind, self.layer = torch, kind, layer
        if kind == "wavlm":
            from transformers import AutoFeatureExtractor, WavLMModel

            self.model = WavLMModel.from_pretrained("microsoft/wavlm-base-plus").eval()
            self.fe = AutoFeatureExtractor.from_pretrained("microsoft/wavlm-base-plus")
            self.name = f"wavlm-L{layer}"
        else:
            from transformers import WhisperFeatureExtractor, WhisperModel

            self.model = WhisperModel.from_pretrained(f"openai/whisper-{size}").encoder.eval()
            self.fe = WhisperFeatureExtractor.from_pretrained(f"openai/whisper-{size}")
            self.name = f"whisper-{size}-L{layer}"

    def _window(self, audio: np.ndarray) -> np.ndarray:
        torch = self.torch
        with torch.inference_mode():
            if self.kind == "wavlm":
                x = self.fe(audio, sampling_rate=SAMPLE_RATE, return_tensors="pt").input_values
                h = self.model(x, output_hidden_states=True).hidden_states[self.layer][0]
            else:
                x = self.fe(audio, sampling_rate=SAMPLE_RATE, return_tensors="pt").input_features
                h = self.model(x, output_hidden_states=True).hidden_states[self.layer][0]
                h = h[: int(len(audio) / SAMPLE_RATE / 0.02)]
        return h.numpy()

    def __call__(self, audio):
        hop, ctx = 0.02, 2.0
        win = 26.0 if self.kind == "whisper" else 10.0
        n_total = int(len(audio) / SAMPLE_RATE / hop)
        out = np.zeros((n_total, 0), dtype=np.float32)
        parts = []
        t = 0.0
        dur = len(audio) / SAMPLE_RATE
        while t < dur:
            a0 = max(0.0, t - ctx)
            a1 = min(dur, t + win + ctx)
            h = self._window(audio[int(a0 * SAMPLE_RATE) : int(a1 * SAMPLE_RATE)])
            i0 = int(round((t - a0) / hop))
            i1 = i0 + int(round((min(dur, t + win) - t) / hop))
            parts.append(h[i0:i1])
            t += win
        out = np.concatenate(parts)[:n_total]
        return out.astype(np.float32), hop, hop


class WhisperStream(Features):
    """Whisper's encoder as a stream would run it: every ``step`` seconds, on the last
    ``ctx + step`` seconds only (no future, no padding to 30 s: positions cut to the length);
    the frames of the new ``step`` are kept. L0 = positions added, Ln = after layer n."""

    def __init__(self, size: str, layer: int, ctx: float, step: float = 0.5) -> None:
        import torch
        from faster_whisper.feature_extractor import FeatureExtractor
        from transformers import WhisperModel

        torch.set_num_threads(4)
        self.torch = torch
        self.enc = WhisperModel.from_pretrained(f"openai/whisper-{size}").encoder.eval()
        self.fe = FeatureExtractor(feature_size=self.enc.config.num_mel_bins)
        self.layer, self.ctx, self.step = layer, ctx, step
        self.name = f"whisper-{size}-L{layer}-s{ctx:g}"
        self.chunk_times: list[float] = []

    def encode(self, audio: np.ndarray) -> np.ndarray:
        torch, enc = self.torch, self.enc
        mel = self.fe(audio, padding=0)
        mel = mel[:, : mel.shape[1] // 2 * 2]
        with torch.inference_mode():
            x = torch.from_numpy(mel)[None].float()
            x = torch.nn.functional.gelu(enc.conv1(x))
            x = torch.nn.functional.gelu(enc.conv2(x)).permute(0, 2, 1)
            x = x + enc.embed_positions.weight[: x.shape[1]]
            for layer in enc.layers[: self.layer]:
                out = layer(x, None)
                x = out[0] if isinstance(out, tuple) else out
        return x[0].numpy()

    def __call__(self, audio):
        hop = 0.02
        dur = len(audio) / SAMPLE_RATE
        parts, t = [], 0.0
        while t < dur:
            a0, a1 = max(0.0, t - self.ctx), min(dur, t + self.step)
            t1 = time.perf_counter()
            h = self.encode(audio[int(a0 * SAMPLE_RATE) : int(a1 * SAMPLE_RATE)])
            self.chunk_times.append(time.perf_counter() - t1)
            keep = int(round((a1 - t) / hop))
            parts.append(h[len(h) - keep :] if keep else h[:0])
            t += self.step
        out = np.concatenate(parts)
        return out.astype(np.float32), hop, hop


def make_features(spec: str) -> Features:
    m = re.fullmatch(r"whisper-(\w+?)-L(\d+)-s([\d.]+)", spec)
    if m:
        return WhisperStream(m.group(1), int(m.group(2)), float(m.group(3)))
    if spec == "mfcc":
        return Mfcc()
    if spec == "oww":
        return Oww()
    m = re.fullmatch(r"wavlm-L(\d+)", spec)
    if m:
        return Hidden("wavlm", int(m.group(1)))
    m = re.fullmatch(r"whisper-(\w+)-L(\d+)", spec)
    if m:
        return Hidden("whisper", int(m.group(2)), m.group(1))
    raise SystemExit(f"Représentation inconnue : {spec}")


def features_of(feat: Features, r: Rec, timing: list[float]) -> tuple[np.ndarray, float, float]:
    path = CACHE / feat.name / f"{r.key}.npz"
    if path.exists():
        z = np.load(path)
        return z["x"], float(z["hop"]), float(z["t0"])
    t = time.perf_counter()
    x, hop, t0 = feat(r.audio)
    timing.append((time.perf_counter() - t) / r.duration)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, x=x, hop=hop, t0=t0)
    return x, hop, t0


# --- matching ---------------------------------------------------------------------------


def normalize(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-8)


def sdtw(query: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Subsequence DTW, steps (1,1), (1,2), (2,1): every query frame counted once, the
    reference read at 0.5x to 2x the template's speed. Mean cosine distance of the best path
    ending at each reference frame."""
    cost = 1.0 - normalize(query) @ normalize(ref).T  # [m, n]
    m, n = cost.shape
    inf = np.float32(np.inf)
    prev2 = np.full(n, inf, dtype=np.float32)
    prev = cost[0].astype(np.float32)  # the template may start anywhere
    for i in range(1, m):
        best = np.full(n, inf, dtype=np.float32)
        best[1:] = prev[:-1]  # (1,1)
        best[2:] = np.minimum(best[2:], prev[:-2])  # (1,2)
        if i >= 2:
            skip = np.full(n, inf, dtype=np.float32)
            skip[1:] = prev2[:-1] + cost[i - 1, 1:]  # (2,1): frame i-1 on the same column
            best = np.minimum(best, skip)
        prev2, prev = prev, cost[i] + best
    return prev / m


@dataclass
class Template:
    position: str
    take: int
    x: np.ndarray


def tight(audio: np.ndarray, start: float, end: float) -> tuple[float, float]:
    """The name's bounds from Silero, inside Whisper's rough word bounds (±0.3 s)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    a0 = max(0.0, start - 0.3)
    clip = audio[int(a0 * SAMPLE_RATE) : int((end + 0.3) * SAMPLE_RATE)]
    found = get_speech_timestamps(clip, VadOptions(min_speech_duration_ms=100, min_silence_duration_ms=150, speech_pad_ms=30))
    if not found:
        return start, end
    s = a0 + found[0]["start"] / SAMPLE_RATE
    e = a0 + found[-1]["end"] / SAMPLE_RATE
    return s, e


def templates_of(feat: Features, recs: list[Rec], take: int, timing) -> list[Template]:
    out = []
    for r in recs:
        if r.key.startswith("tune-") and r.take == take:
            x, hop, t0 = features_of(feat, r, timing)
            for s, e in r.names:
                s, e = tight(r.audio, s, e)
                if feat.name == "oww":  # an embedding covers 0.76 s: those holding the whole name
                    i0, i1 = int((e - t0) / hop), int((s + 0.76 - t0) / hop) + 2
                else:
                    i0, i1 = int((s - t0) / hop), int((e - t0) / hop) + 1
                i0 = max(0, i0)
                if i1 - i0 >= 2:
                    out.append(Template(r.position, take, x[i0:i1]))
    return out


def evaluate(spec: str, recs: list[Rec], *, verbose: bool) -> dict:
    feat = make_features(spec)
    timing: list[float] = []
    report = {}
    for fold_take in (1, 2):
        templates = templates_of(feat, recs, fold_take, timing)
        # Scores per recording and per position: best match ending at each frame.
        pos_scores: dict[str, list[float]] = {p: [] for p in ("pooled", *POSITIONS)}
        rows = []  # (rec, name idx, {class: best score})
        negatives: dict[str, list[tuple[float, str, float]]] = {p: [] for p in ("pooled", *POSITIONS)}
        reals = []
        t_match = 0.0
        neg_s = 0.0
        for r in recs:
            if r.key.startswith("tune-") and r.take == fold_take:
                continue  # the templates' own recording
            x, hop, t0 = features_of(feat, r, timing)
            if len(x) < 4:
                continue
            t = time.perf_counter()
            per_class = {}
            for p in POSITIONS:
                curves = [sdtw(tp.x, x) for tp in templates if tp.position == p]
                per_class[p] = np.min(curves, axis=0) if curves else np.full(len(x), np.inf)
            per_class["pooled"] = np.min([per_class[p] for p in POSITIONS], axis=0)
            t_match += time.perf_counter() - t
            times = t0 + hop * np.arange(len(x))
            near_name = np.zeros(len(x), dtype=bool)
            slack = 0.9 if spec == "oww" else 0.4
            for k, (s, e) in enumerate(r.names):
                win = (times >= s) & (times <= e + slack)
                margin = 0.5 if r.wake else 1.5  # a real Jason's place is less sure
                near_name |= (times >= s - margin) & (times <= e + slack + margin)
                best = {c: float(per_class[c][win].min()) if win.any() else np.inf for c in per_class}
                (rows if r.wake else reals).append((r.key, k, best))
            neg = ~near_name
            if r.key.startswith("tune-"):  # a sixth « Jason » said, not labelled: no negatives there
                neg[:] = False
            neg_s += neg.sum() * hop
            for c in per_class:
                curve = per_class[c]
                # Separate false wakes: local runs, best score of each, 1 s apart.
                order = np.argsort(np.where(neg, curve, np.inf))
                taken: list[float] = []
                for j in order[:400]:
                    if not neg[j] or not np.isfinite(curve[j]):
                        break
                    if all(abs(times[j] - u) > 1.0 for u in taken):
                        taken.append(times[j])
                        negatives[c].append((float(curve[j]), r.key, float(times[j])))
                        if len(taken) >= 5:
                            break
        for c in negatives:
            negatives[c].sort()
        res = {"templates": len(templates), "names": len(rows), "neg_minutes": neg_s / 60 / 1}
        for c in ("pooled", *POSITIONS):
            neg = negatives[c]
            thr0 = neg[0][0] if neg else np.inf  # strict: no false wake at all
            scores = np.array([b[c] for _, _, b in rows])
            res[c] = {
                "recall@0FA": float((scores < thr0).mean()),
                "recall@3FA": float((scores < neg[3][0]).mean()) if len(neg) > 3 else None,
                "worst_name": float(scores.max()),
                "best_negative": neg[0] if neg else None,
            }
        # Per-class thresholds: each class fires under its own strict threshold.
        thr = {p: negatives[p][0][0] for p in POSITIONS if negatives[p]}
        any_class = [any(b[p] < thr[p] for p in thr) for _, _, b in rows]
        res["any_class@0FA"] = float(np.mean(any_class))
        res["real_jason"] = [(k, round(b["pooled"], 3)) for k, _, b in reals]
        res["match_s_per_audio_s"] = t_match / max(1e-9, sum(r.duration for r in recs))
        report[f"fold{fold_take}"] = res
        if verbose:
            missed = [(k, round(b["pooled"], 3)) for k, _, b in rows if b["pooled"] >= thr0]
            print(f"  pli {fold_take} : manqués à 0 faux réveil : {missed}")
            print(f"  pli {fold_take} : négatifs les plus proches : {[(round(s, 3), k, round(t, 1)) for s, k, t in negatives['pooled'][:5]]}")
    report["features_s_per_audio_s"] = float(np.mean(timing)) if timing else None
    if getattr(feat, "chunk_times", None):
        report["chunk_ms_median"] = 1000 * float(np.median(feat.chunk_times))
    return report


CONFIRM_PROMPT = "Bon, c'est fait. Jason, ouvre le dossier Documents."


def fusion(spec: str, recs: list[Rec], thresholds: list[float]) -> None:
    """The comparison raises an alert (wider threshold); Whisper turbo confirms on the seconds
    around it: the name must start a sentence (first word, after . ! ? …, or after a pause)."""
    from aivoicecontrol.stt.local import FasterWhisperEngine

    feat = make_features(spec)
    engine = FasterWhisperEngine("large-v3-turbo")
    engine.load()
    cache: dict[tuple[str, float], list] = {}
    for fold_take in (1, 2):
        templates = templates_of(feat, recs, fold_take, [])
        events = []  # (score, rec, time, kind)
        names_total = 0
        for r in recs:
            if r.key.startswith("tune-"):
                continue  # names in a row, a sixth one unlabelled: not representative
            x, hop, t0 = features_of(feat, r, [])
            curve = np.min([sdtw(tp.x, x) for tp in templates], axis=0)
            times = t0 + hop * np.arange(len(x))
            names_total += len(r.names) if r.wake else 0
            order = np.argsort(curve)
            taken: list[float] = []
            for j in order:
                if curve[j] > max(thresholds):
                    break
                if all(abs(times[j] - u) > 1.0 for u in taken):
                    taken.append(float(times[j]))
                    kind = "other"
                    for s, e in r.names:
                        if s - 0.3 <= times[j] <= e + 0.9:
                            kind = "name" if r.wake else "real"
                    events.append((float(curve[j]), r, float(times[j]), kind))
        print(f"\n== fusion {spec}, pli {fold_take} : {len(events)} alertes sous {max(thresholds)}, {names_total} prénoms ==")
        decided = []
        for score, r, te, kind in events:
            key = (r.key, round(te, 2))
            if key not in cache:
                a0 = max(0.0, te - 3.0)
                clip = r.audio[int(a0 * SAMPLE_RATE) : int((te + 2.5) * SAMPLE_RATE)]
                segments, _ = engine._model.transcribe(
                    clip, language="fr", beam_size=1, vad_filter=False, word_timestamps=True,
                    condition_on_previous_text=False, initial_prompt=CONFIRM_PROMPT,
                )  # fmt: skip
                words = [(w.word, a0 + w.start, a0 + w.end) for seg in segments for w in (seg.words or [])]
                cache[key] = words
            words = cache[key]
            # The name nearest the alert (its end around the alert's time).
            cands = [i for i, (w, ws, we) in enumerate(words) if is_name(w) and te - 1.5 <= we <= te + 1.0]
            starts = punct = pause = False
            if cands:
                i = min(cands, key=lambda k: abs(words[k][2] - te))
                prev = words[i - 1] if i > 0 else None
                starts = prev is None
                punct = prev is not None and prev[0].strip()[-1:] in ".!?…"
                pause = prev is not None and words[i][1] - prev[2] >= 0.3
            text = "".join(w for w, _, _ in words).strip()
            decided.append((score, kind, bool(cands), starts, punct, pause, r.key, te, text))
        for thr in thresholds:
            for rule in ("nom", "nom+début", "nom+début|ponct", "nom+début|ponct|pause"):
                def ok(d):
                    _, _, has, starts, punct, pause, *_ = d
                    if rule == "nom":
                        return has
                    if rule == "nom+début":
                        return has and starts
                    if rule == "nom+début|ponct":
                        return has and (starts or punct)
                    return has and (starts or punct or pause)
                kept = [d for d in decided if d[0] <= thr and ok(d)]
                found = len({(d[6], round(d[7])) for d in kept if d[1] == "name"})
                real = sum(d[1] == "real" for d in kept)
                other = sum(d[1] == "other" for d in kept)
                alerts = sum(d[0] <= thr for d in decided)
                print(f"  seuil {thr:.2f} {rule:22s} prénoms {found}/{names_total}  vrais Jason {real}  autres faux réveils {other}  (alertes {alerts})")
        for d in decided:
            if d[0] <= max(thresholds) and d[1] != "other" or (d[0] <= max(thresholds) and d[2]):
                print(f"    {d[1]:5s} {d[0]:.3f} nom={d[2]:d} début={d[3]:d} ponct={d[4]:d} pause={d[5]:d}  {d[6]} @{d[7]:.1f}  « {d[8][:80]} »")


def show(spec: str, rep: dict) -> None:
    print(f"\n== {spec} ==  (calcul de la représentation : {rep['features_s_per_audio_s']} s par seconde d'audio ; par bloc : {rep.get('chunk_ms_median')} ms)")
    for f in ("fold1", "fold2"):
        r = rep[f]
        line = f"  {f}: {r['templates']} modèles, {r['names']} prénoms, {r['neg_minutes']:.1f} min sans prénom"
        print(line)
        for c in ("pooled", *POSITIONS):
            x = r[c]
            bn = x["best_negative"]
            print(
                f"    {c:7s} trouvés sans faux réveil {x['recall@0FA']:.0%}  (avec 3 : {x['recall@3FA'] if x['recall@3FA'] is None else format(x['recall@3FA'], '.0%')})"
                f"  pire prénom {x['worst_name']:.3f}  meilleur négatif {bn[0]:.3f} ({bn[1]} à {bn[2]:.1f} s)"
            )
        print(f"    une classe par distance, seuils propres : {r['any_class@0FA']:.0%}")
        print(f"    vrais Jason (score) : {r['real_jason']}")
        print(f"    comparaison : {r['match_s_per_audio_s']:.3f} s par seconde d'audio")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--labels", action="store_true", help="label the names with Whisper (GPU)")
    parser.add_argument("--baseline", action="store_true", help="replay the current standby")
    parser.add_argument("--features", nargs="*", default=[], help="representations to compare")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--fusion", help="representation for the comparison + Whisper confirmation")
    parser.add_argument("--thresholds", nargs="*", type=float, default=[0.33, 0.36, 0.40])
    args = parser.parse_args()
    recs = load_recs()
    print(f"{len(recs)} enregistrements, {sum(r.duration for r in recs) / 60:.1f} min")
    if args.labels or not LABELS.exists():
        make_labels(recs)
    attach_labels(recs)
    if args.baseline:
        baseline(recs)
    if args.fusion:
        fusion(args.fusion, recs, args.thresholds)
    out = {}
    for spec in args.features:
        out[spec] = evaluate(spec, recs, verbose=args.verbose)
        show(spec, out[spec])
    if out:
        path = RESULTS / "wake_match.json"
        old = json.loads(path.read_text()) if path.exists() else {}
        old.update(out)
        path.write_text(json.dumps(old, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
