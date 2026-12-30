"""The assistant's name recognized in the user's own voice (spike 4.4, spikes/REPORT.md).

The user says the name a few times near the microphone, at their usual place and far away
(settings, « Écoute » tab). Each take becomes a *template*: the sequence of representations
of the sound given by Whisper base's encoder (OpenAI, MIT licence), one every 20 ms. While
listening, the same representation is computed on the last 2.5 seconds every 0.5 seconds, on
the processor (~30 ms), and compared with every template by subsequence DTW: a template may
be found anywhere, said up to twice faster or slower. A close match is an *alert*; Whisper
then confirms that the name starts a sentence (wake/names.py, :func:`name_starts_sentence`),
which rules out the real Jason of a conversation (« Tu as vu Jason ce matin ? »).

On the spike's recordings: 50 names out of 50, including those said without a pause before
them and from across the room (the current standby: 42), no real Jason, no false wake over
15 minutes of speech and radio. The name is found as soon as it is said, anywhere in a
sentence, without transcribing the conversations.

The encoder is written here with numpy (no PyTorch): 6 transformer layers fed with the
log-mel spectrogram of faster-whisper. Its weights are read from the official checkpoint
(``openai/whisper-base``, pinned revision), downloaded once (290 MB, encoder: 107 MB in
memory). The user's templates stay on this computer (``~/.local/share/orapheo/voice``).
"""

from __future__ import annotations

import json
import logging
import struct
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from orapheo.appdirs import replace_file
from orapheo.audio.wav import SAMPLE_RATE
from orapheo.translations import N_, tr

log = logging.getLogger(__name__)

REPO = "openai/whisper-base"
FILENAME = "model.safetensors"
REVISION = "e37978b90ca9030d5170a5c07aadb050351a65bb"  # pinned: the model checked in spike 4.4
ENCODER_ID = f"whisper-base@{REVISION[:12]}/L6"  # templates made with another one are unusable

HOP_S = 0.02  # one representation every 20 ms
STEP_S = 0.5  # computed every half second...
CONTEXT_S = 2.0  # ... on that much audio before the new half second
POSITIONS = ("near", "usual", "far")
POSITION_LABELS = {  # translated where shown
    "near": N_("près du micro"), "usual": N_("à votre place habituelle"), "far": N_("loin du micro"),
}  # fmt: skip
THRESHOLD = 0.36  # alert under this mean distance (spike 4.4: 50/50 names with the confirmation)
# From this score on, a request without the name in its text was not for the assistant (a laptop
# hearing the household, 20-28 December 2026: 39 of 41 such requests were conversations or the
# television; the real calls scored 0.11 to 0.31, their text holding the name but twice).
DOUBTFUL_SCORE = 0.28
MAX_THRESHOLD = 0.40  # beyond, alerts on almost any word (Whisper confirms them all: costly)
COOLDOWN_S = 1.0  # one alert per name: the next ones this close are the same name
# A take that looks like the room's noise more than like a word: a far take where the name was
# not heard, only the noise around it (seen: 3 far takes out of 9 at 0.12-0.19 from pure noise,
# alerting every few seconds in a noisy room, each one transcribed by Whisper for nothing).
NOISE_DB = 6.0  # background: frames less than this above the recording's floor...
NOISE_PAD_S = 0.3  # ... this far from any take
MIN_GAP_FRAMES = 10
PROBE_HITS = 2  # in standby, a template close to the room's noise this many times is set aside
MIN_KEPT = 3  # never fewer templates than this (the name would no longer be found)


# --- the encoder ------------------------------------------------------------------------


def _read_safetensors(path: str, prefix: str) -> dict[str, np.ndarray]:
    """The float32 tensors whose name starts with ``prefix`` (safetensors: an 8-byte header
    length, a JSON header, then the raw data)."""
    with open(path, "rb") as f:
        size = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(size))
    data = np.memmap(path, dtype=np.uint8, mode="r", offset=8 + size)
    out = {}
    for name, info in header.items():
        if name == "__metadata__" or not name.startswith(prefix):
            continue
        if info["dtype"] != "F32":
            raise ValueError(f"{name}: {info['dtype']} tensors are not supported")
        begin, end = info["data_offsets"]
        out[name[len(prefix) :]] = np.array(data[begin:end].view(np.float32).reshape(info["shape"]))
    return out


def _model_path() -> str:
    from huggingface_hub import hf_hub_download

    try:  # cached: no network access at all
        return hf_hub_download(REPO, FILENAME, revision=REVISION, local_files_only=True)
    except Exception:
        log.info("Whisper base not cached: downloading it (290 MB, once)")
        return hf_hub_download(REPO, FILENAME, revision=REVISION)


def _erf(x: np.ndarray) -> np.ndarray:
    """Abramowitz and Stegun 7.1.26 (error under 1.5e-7): numpy has no erf."""
    sign = np.sign(x)
    x = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * x)
    poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))))
    return sign * (1.0 - poly * np.exp(-x * x))


def _gelu(x: np.ndarray) -> np.ndarray:
    return 0.5 * x * (1.0 + _erf(x * 0.7071067811865476))  # Python floats: float32 stays float32


def _layer_norm(x: np.ndarray, weight: np.ndarray, bias: np.ndarray) -> np.ndarray:
    mean = x.mean(-1, keepdims=True)
    var = ((x - mean) ** 2).mean(-1, keepdims=True)
    return (x - mean) / np.sqrt(var + 1e-5) * weight + bias


def _conv1d(x: np.ndarray, weight: np.ndarray, bias: np.ndarray, stride: int) -> np.ndarray:
    """x [C_in, T], weight [C_out, C_in, 3], padding 1 -> [C_out, T / stride]."""
    padded = np.pad(x, ((0, 0), (1, 1)))
    length = (padded.shape[1] - 3) // stride + 1
    cols = np.stack([padded[:, k : k + stride * (length - 1) + 1 : stride] for k in range(3)], axis=1)
    return np.einsum("oik,ikt->ot", weight, cols, optimize=True) + bias[:, None]


class Encoder:
    """Whisper base's encoder (output of its 6th layer, before the final normalization), on
    audio of any length up to 30 s: the positions are cut to the length instead of padding the
    audio to 30 s, as a stream needs."""

    heads = 8

    def __init__(self, weights: dict[str, np.ndarray] | None = None) -> None:
        self._w = weights
        self._mel = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._w is None:
                t = time.perf_counter()
                self._w = _read_safetensors(_model_path(), "model.encoder.")
                log.info("Voice encoder loaded in %.1f s", time.perf_counter() - t)
            if self._mel is None:
                from faster_whisper.feature_extractor import FeatureExtractor

                self._mel = FeatureExtractor(feature_size=80)

    @property
    def layers(self) -> int:
        return 1 + max(int(k.split(".")[1]) for k in self._w if k.startswith("layers."))

    def __call__(self, audio: np.ndarray) -> np.ndarray:
        """Representations [T, 512] of ``audio`` (16 kHz), one per 20 ms."""
        self.load()
        w = self._w
        mel = self._mel(np.asarray(audio, dtype=np.float32), padding=0)
        mel = mel[:, : mel.shape[1] // 2 * 2].astype(np.float32)
        x = _gelu(_conv1d(mel, w["conv1.weight"], w["conv1.bias"], 1))
        x = _gelu(_conv1d(x, w["conv2.weight"], w["conv2.bias"], 2)).T  # [T, 512]
        x = x + w["embed_positions.weight"][: len(x)]
        heads, size = self.heads, x.shape[1] // self.heads
        for i in range(self.layers):
            p = f"layers.{i}."
            h = _layer_norm(x, w[p + "self_attn_layer_norm.weight"], w[p + "self_attn_layer_norm.bias"])
            scale = float(size) ** -0.5
            q = (h @ w[p + "self_attn.q_proj.weight"].T + w[p + "self_attn.q_proj.bias"]) * scale
            k = h @ w[p + "self_attn.k_proj.weight"].T
            v = h @ w[p + "self_attn.v_proj.weight"].T + w[p + "self_attn.v_proj.bias"]
            q, k, v = (a.reshape(len(x), heads, size).transpose(1, 0, 2) for a in (q, k, v))
            scores = q @ k.transpose(0, 2, 1)
            scores = np.exp(scores - scores.max(-1, keepdims=True))
            scores /= scores.sum(-1, keepdims=True)
            attn = (scores @ v).transpose(1, 0, 2).reshape(len(x), -1)
            x = x + attn @ w[p + "self_attn.out_proj.weight"].T + w[p + "self_attn.out_proj.bias"]
            h = _layer_norm(x, w[p + "final_layer_norm.weight"], w[p + "final_layer_norm.bias"])
            h = _gelu(h @ w[p + "fc1.weight"].T + w[p + "fc1.bias"])
            x = x + h @ w[p + "fc2.weight"].T + w[p + "fc2.bias"]
        return x.astype(np.float32)


class FeatureStream:
    """The encoder run as audio comes: every ``STEP_S`` of new audio, on the last
    ``CONTEXT_S + STEP_S``; the representations of the new half second are given out."""

    def __init__(self, encoder: Callable[[np.ndarray], np.ndarray]) -> None:
        self.encoder = encoder
        self.reset()

    def reset(self) -> None:
        self._audio = np.zeros(0, dtype=np.float32)  # context + new audio
        self._new = 0  # samples not encoded yet

    def skip(self, audio: np.ndarray) -> None:
        """Audio kept as context only (silence): the speech after it is encoded as if the
        stream had never stopped, like the templates."""
        keep = int((CONTEXT_S + STEP_S) * SAMPLE_RATE)
        self._audio = np.concatenate([self._audio, np.asarray(audio, dtype=np.float32)])[-keep:]
        self._new = 0

    def push(self, audio: np.ndarray) -> list[np.ndarray]:
        """Representations ([n, 512] blocks) of each half second completed by ``audio``."""
        step = int(STEP_S * SAMPLE_RATE)
        keep = int((CONTEXT_S + STEP_S) * SAMPLE_RATE)
        self._audio = np.concatenate([self._audio, np.asarray(audio, dtype=np.float32)])
        self._new += len(audio)
        out = []
        while self._new >= step:
            end = len(self._audio) - (self._new - step)
            window = self._audio[max(0, end - keep) : end]
            out.append(self.encoder(window)[-round(STEP_S / HOP_S) :])
            self._new -= step
        self._audio = self._audio[-(keep + self._new) :]
        return out


def stream_features(audio: np.ndarray, encoder: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """Representations of a whole recording, computed as a stream would (frame k ends at
    ``(k + 1) * HOP_S`` seconds). Templates must be made this way to match the stream."""
    stream = FeatureStream(encoder)
    step = int(STEP_S * SAMPLE_RATE)
    audio = np.asarray(audio, dtype=np.float32)
    padded = np.pad(audio, (0, -len(audio) % step))
    blocks = stream.push(padded)
    return np.concatenate(blocks) if blocks else np.zeros((0, 512), dtype=np.float32)


# --- comparison -------------------------------------------------------------------------


def _unit(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-8)


def sdtw(query: np.ndarray, ref: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Subsequence DTW of ``query`` (a template) over ``ref``, steps (1,1), (1,2), (2,1):
    every template frame counted once, ``ref`` read at 0.5x to 2x the template's speed.
    Returns, for each frame of ``ref``, the mean cosine distance of the best match ending
    there, and the frame where that match starts."""
    cost = 1.0 - _unit(query) @ _unit(ref).T  # [m, n]
    m, n = cost.shape
    inf = np.float32(np.inf)
    prev2 = np.full(n, inf, dtype=np.float32)
    start2 = np.zeros(n, dtype=np.int64)
    prev = cost[0].astype(np.float32)  # the template may start anywhere
    start = np.arange(n)
    for i in range(1, m):
        cands = np.full((3, n), inf, dtype=np.float32)
        starts = np.zeros((3, n), dtype=np.int64)
        cands[0, 1:], starts[0, 1:] = prev[:-1], start[:-1]  # (1,1)
        cands[1, 2:], starts[1, 2:] = prev[:-2], start[:-2]  # (1,2)
        if i >= 2:  # (2,1): frame i-1 on the same column
            cands[2, 1:], starts[2, 1:] = prev2[:-1] + cost[i - 1, 1:], start2[:-1]
        best = cands.argmin(0)
        cols = np.arange(n)
        prev2, start2 = prev, start
        prev, start = cost[i] + cands[best, cols], starts[best, cols]
    return prev / m, start


@dataclass
class Alert:
    score: float  # mean distance to the closest template
    start_ago: float  # seconds before the end of the audio received: the name's start...
    end_ago: float  # ... and its end
    position: str = ""
    template: int = -1  # index in the model's templates


class VoiceMatcher:
    """Compares the stream with the user's templates; alerts when the name seems said."""

    def __init__(self, model: VoiceModel, encoder: Callable[[np.ndarray], np.ndarray]) -> None:
        self.model = model
        self.stream = FeatureStream(encoder)
        self.ring = round((CONTEXT_S + 1.0) / HOP_S)  # longer than any name said slowly
        # Set aside for the session (kept through reset()): close to the room's noise.
        self.muted: set[int] = set()
        self._noise_hits: dict[int, int] = {}
        self.reset()

    def background(self, audio: np.ndarray) -> list[tuple[int, str, float]]:
        """``audio``: the room without speech (Silero hears none). A template as close to it as
        to the name would alert on the noise all day: after ``PROBE_HITS`` such probes it is set
        aside for the session. Returns those set aside now: (index, position, distance)."""
        feats = stream_features(audio, self.stream.encoder)
        out = []
        for i, (position, template) in enumerate(self.model.templates):
            if i in self.muted or len(feats) < len(template) // 2 + 2:
                continue
            distance = float(sdtw(template, feats)[0][len(template) // 2 :].min())
            if distance >= self.model.threshold:
                continue
            self._noise_hits[i] = self._noise_hits.get(i, 0) + 1
            if self._noise_hits[i] >= PROBE_HITS and len(self.model.templates) - len(self.muted) > MIN_KEPT:
                self.muted.add(i)
                out.append((i, position, distance))
        return out

    def reset(self) -> None:
        self.stream.reset()
        self._feats = np.zeros((0, 512), dtype=np.float32)
        self._received = 0  # samples given since the reset
        self._last_alert: float | None = None  # seconds (since the reset) of the last alert's end

    def push(self, audio: np.ndarray, *, active: bool = True) -> list[Alert]:
        """Audio as it comes. ``active`` false (no speech for a while): nothing is computed,
        silence cannot hold the name."""
        self._received += len(audio)
        if not active:
            self.stream.skip(audio)
            self._feats = self._feats[:0]
            return []
        alerts = []
        for block in self.stream.push(audio):
            self._feats = np.concatenate([self._feats, block])[-self.ring :]
            alert = self._compare(len(block))
            if alert is not None:
                alerts.append(alert)
        return alerts

    def _compare(self, new: int) -> Alert | None:
        """Best match ending in the ``new`` last frames."""
        best = (np.inf, 0, 0, "", -1)
        for index, (position, template) in enumerate(self.model.templates):
            if len(self._feats) < 2:
                break
            if index in self.muted:
                continue
            cost, start = sdtw(template, self._feats)
            j = len(cost) - new + int(np.argmin(cost[-new:]))
            if cost[j] < best[0]:
                best = (float(cost[j]), int(start[j]), j, position, index)
        score, first, last, position, index = best
        if score >= self.model.threshold:
            return None
        now = self._received / SAMPLE_RATE
        pending = self.stream._new / SAMPLE_RATE  # received, not encoded yet
        end_ago = (len(self._feats) - 1 - last) * HOP_S + pending
        start_ago = (len(self._feats) - first) * HOP_S + pending
        end = now - end_ago
        if self._last_alert is not None and end - self._last_alert < COOLDOWN_S:
            return None
        self._last_alert = end
        return Alert(score, start_ago, end_ago, position, index)


# --- the user's voice: templates, saved on this computer ---------------------------------


def _slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.lower())
    return "".join(c for c in text if c.isalnum()) or "name"


def voice_dir() -> Path:
    from orapheo.appdirs import data_dir

    return data_dir() / "voice"


def voice_path(name: str) -> Path:
    return voice_dir() / f"{_slug(name)}.npz"


@dataclass
class VoiceModel:
    name: str
    templates: list[tuple[str, np.ndarray]]  # (position, representations)
    threshold: float = THRESHOLD
    created: str = ""
    encoder: str = ENCODER_ID

    def save(self, path: Path | None = None) -> Path:
        path = path or voice_path(self.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": self.name,
            "threshold": self.threshold,
            "created": self.created,
            "encoder": self.encoder,
            "positions": [p for p, _ in self.templates],
        }
        arrays = {f"t{i}": t for i, (_, t) in enumerate(self.templates)}
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, meta=np.array(json.dumps(meta)), **arrays)
        replace_file(tmp, path)
        return path

    @classmethod
    def load(cls, path: Path) -> VoiceModel:
        with np.load(path) as z:
            meta = json.loads(str(z["meta"]))
            templates = [(p, z[f"t{i}"].astype(np.float32)) for i, p in enumerate(meta["positions"])]
        return cls(meta["name"], templates, meta["threshold"], meta.get("created", ""), meta["encoder"])

    @classmethod
    def for_name(cls, name: str) -> VoiceModel | None:
        """The user's recording of ``name``, if usable with this encoder."""
        path = voice_path(name)
        if not path.exists():
            return None
        try:
            model = cls.load(path)
        except Exception:
            log.exception("Voice recording unreadable: %s", path)
            return None
        if model.encoder != ENCODER_ID or not model.templates:
            log.warning("Voice recording made for another model: to record again")
            return None
        return model

    def count(self, position: str) -> int:
        return sum(p == position for p, _ in self.templates)


def recorded_names() -> list[str]:
    """The names recorded in the user's voice and usable with this encoder."""
    folder = voice_dir()
    if not folder.is_dir():
        return []
    names = []
    for path in sorted(folder.glob("*.npz")):
        if path.name.endswith(".tmp.npz"):
            continue
        try:
            model = VoiceModel.load(path)
        except Exception:
            continue
        if model.encoder == ENCODER_ID and model.templates:
            names.append(model.name)
    return names


def other_recorded_names(name: str) -> list[str]:
    """The names recorded in the user's voice when ``name`` is not: changing the name without
    recording it again leaves the slower wake by transcription (up to ~3 s after the name)."""
    if voice_path(name).exists() and VoiceModel.for_name(name) is not None:
        return []
    return [n for n in recorded_names() if _slug(n) != _slug(name)]


# --- the tuning: takes found in a recording, checked, made into templates -----------------


TAKES_ASKED = 5  # the user says the name this many times per position (ui/voice.py)
TAKE_MIN_VOICE = 0.15  # a sound Silero hears no voice in is not a take (see find_takes)


def voice_in(clip: np.ndarray) -> float:
    """Silero's highest speech probability in ``clip``, from a fresh state."""
    from orapheo.wake.vad import FRAME, StreamingVad

    clip = clip[: len(clip) // FRAME * FRAME]
    if not len(clip):
        return 0.0
    return float(StreamingVad(reset_after_s=0)(clip).max())


def find_takes(
    audio: np.ndarray, voice: Callable[[np.ndarray], float] = voice_in
) -> list[tuple[float, float]]:
    """The name said several times with pauses: each word's bounds (seconds). Found by the
    sound's level (Silero misses the name said from afar), then tightened by Silero when it
    hears it. A sound in which Silero hears no voice at all (``voice`` under
    ``TAKE_MIN_VOICE``) is left out: far from the microphone, the voice is barely above the
    room, whose own surges were taken for names (9 takes for 5 names said, seen twice; on a
    recording of the room alone, 5 « takes » at 0.03-0.09, names said from afar 0.31 or more)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    hop = 0.01
    n = int(hop * SAMPLE_RATE)
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    if not len(frames):
        return []
    db = 10 * np.log10((frames**2).mean(1) + 1e-12)
    on = db > np.percentile(db, 10) + 10.0
    bridge = round(0.25 / hop)
    takes, i = [], 0
    while i < len(on):
        if not on[i]:
            i += 1
            continue
        j = i
        while j < len(on) and on[j : j + bridge].any():
            j += 1
        s, e = i * hop, j * hop + 0.12  # the quieter « -son »
        if 0.2 <= j * hop - s <= 1.5:  # a word, not a click nor a sentence
            a0 = max(0.0, s - 0.3)
            clip = audio[int(a0 * SAMPLE_RATE) : int((e + 0.3) * SAMPLE_RATE)]
            if voice(clip) < TAKE_MIN_VOICE:
                i = j
                continue
            found = get_speech_timestamps(
                clip, VadOptions(min_speech_duration_ms=100, min_silence_duration_ms=150, speech_pad_ms=30)
            )
            if found:
                s = a0 + found[0]["start"] / SAMPLE_RATE
                e = a0 + found[-1]["end"] / SAMPLE_RATE
            takes.append((round(s, 2), round(e, 2)))
        i = j
    return takes


def _background(audio: np.ndarray, feats: np.ndarray, takes: list[tuple[float, float]]) -> list[np.ndarray]:
    """The recording's background between the takes: runs of representations far from every
    take and quiet (a faint name the level missed stays out)."""
    n = int(HOP_S * SAMPLE_RATE)
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    if not len(frames):
        return []
    db = 10 * np.log10((frames**2).mean(1) + 1e-12)
    quiet = db < np.percentile(db, 10) + NOISE_DB
    keep = np.zeros(len(feats), dtype=bool)
    keep[: min(len(feats), len(quiet))] = quiet[: len(feats)]
    for s, e in takes:
        keep[max(0, int((s - NOISE_PAD_S) / HOP_S)) : int((e + NOISE_PAD_S) / HOP_S) + 1] = False
    runs, i = [], 0
    while i < len(keep):
        if not keep[i]:
            i += 1
            continue
        j = i
        while j < len(keep) and keep[j]:
            j += 1
        if j - i >= MIN_GAP_FRAMES:
            runs.append(feats[i:j])
        i = j
    return runs


def _template(feats: np.ndarray, start: float, end: float) -> np.ndarray:
    i0 = max(0, int((start - HOP_S) / HOP_S))
    i1 = int((end - HOP_S) / HOP_S) + 1
    return feats[i0:i1]


@dataclass
class Tuning:
    """What the tuning found, for the user."""

    takes: dict[str, int] = field(default_factory=dict)  # names found per position
    outliers: dict[str, int] = field(default_factory=dict)  # takes unlike the others
    noisy: dict[str, int] = field(default_factory=dict)  # takes like the room's noise
    closest_other: float | None = None  # best score on the sentence without the name
    warnings: list[str] = field(default_factory=list)


def build_voice(
    name: str,
    recordings: dict[str, np.ndarray],
    encoder: Callable[[np.ndarray], np.ndarray],
    calibration: np.ndarray | None = None,
    voice: Callable[[np.ndarray], float] = voice_in,
) -> tuple[VoiceModel, Tuning]:
    """Templates from ``recordings`` (position -> the name said ~5 times with pauses); each
    take is checked against the others; ``calibration``, a sentence without the name, tells
    how close ordinary words come."""
    tuning = Tuning()
    templates: list[tuple[str, np.ndarray]] = []
    spans: list[tuple[str, int, np.ndarray, float, float]] = []  # position, index, feats, s, e
    background: list[np.ndarray] = []
    for position in POSITIONS:
        audio = recordings.get(position)
        if audio is None:
            continue
        feats = stream_features(audio, encoder)
        takes = find_takes(audio, voice)
        background += _background(audio, feats, takes)
        tuning.takes[position] = len(takes)
        for s, e in takes:
            t = _template(feats, s, e)
            if len(t) >= 3:
                spans.append((position, len(templates), feats, s, e))
                templates.append((position, t))
    # Each take against the others (leave one out): one unlike them all is a bad take.
    scores = []
    for position, index, feats, s, e in spans:
        i0, i1 = int(s / HOP_S), int((e + 0.4) / HOP_S) + 1
        best = min(
            (float(sdtw(t, feats)[0][i0:i1].min()) for k, (_, t) in enumerate(templates) if k != index),
            default=np.inf,
        )
        scores.append(best)
        if best >= MAX_THRESHOLD:
            tuning.outliers[position] = tuning.outliers.get(position, 0) + 1
    # A take as close to the background as a name: the noise, not the name.
    noisy = []
    for (position, template), score in zip(templates, scores, strict=True):
        near_noise = min(
            (
                float(sdtw(template, g)[0][len(template) // 2 :].min())
                for g in background
                if len(g) > len(template) // 2 + 1
            ),
            default=np.inf,
        )
        is_noise = score < MAX_THRESHOLD and near_noise < THRESHOLD
        noisy.append(is_noise)
        if is_noise:
            tuning.noisy[position] = tuning.noisy.get(position, 0) + 1
    good = [
        (p, t) for (p, t), s, n in zip(templates, scores, noisy, strict=True) if s < MAX_THRESHOLD and not n
    ]
    threshold = THRESHOLD
    usual = sorted(s for s, n in zip(scores, noisy, strict=True) if s < MAX_THRESHOLD and not n)
    if usual:  # takes far from each other: a looser threshold (Whisper still confirms)
        p90 = usual[min(len(usual) - 1, int(0.9 * len(usual)))]
        threshold = float(min(MAX_THRESHOLD, max(THRESHOLD, p90 + 0.02)))
    if calibration is not None and good:
        feats = stream_features(calibration, encoder)
        if len(feats) > 2:
            tuning.closest_other = min(float(sdtw(t, feats)[0].min()) for _, t in good)
    for position in POSITIONS:
        if position not in recordings:
            continue
        found = (
            tuning.takes.get(position, 0) - tuning.outliers.get(position, 0) - tuning.noisy.get(position, 0)
        )
        label = tr(POSITION_LABELS[position]).capitalize()
        if found < 3:
            tuning.warnings.append(
                tr("{where} : {count} prénom(s) bien entendu(s) seulement, à recommencer.").format(
                    where=label, count=found
                )
            )
        elif tuning.outliers.get(position):
            tuning.warnings.append(
                tr("{where} : {count} prise(s) ne ressemble(nt) pas aux autres, écartée(s).").format(
                    where=label, count=tuning.outliers[position]
                )
            )
        if tuning.noisy.get(position) and found >= 3:
            tuning.warnings.append(
                tr(
                    "{where} : {count} prise(s) ressemble(nt) au bruit de la pièce plus qu'au prénom, "
                    "écartée(s)."
                ).format(where=label, count=tuning.noisy[position])
            )
    if tuning.closest_other is not None and tuning.closest_other < threshold - 0.06:
        tuning.warnings.append(
            tr(
                "Certains mots de la phrase ressemblent beaucoup au prénom : il sera vérifié plus souvent "
                "(sans conséquence, sinon un peu de calcul)."
            )
        )
    model = VoiceModel(name, good, threshold, time.strftime("%Y-%m-%d %H:%M"))
    return model, tuning
