"""Spike 2.0.1 — benchmark faster-whisper on the French dictation corpus.

Transcribes every recording in tests/corpus/audio/ and reports, per item:
latency, real-time factor, raw transcript, and word error rate (WER) against
the text that was read aloud (raw transcript, before any post-processing).

Usage:
    uv run --extra cuda python spikes/bench_stt.py [--model large-v3-turbo]
        [--device cuda] [--compute-type float16] [--beam-size 5] [--no-vad]
        [--only ID ...] [--out results.json]
"""

import argparse
import glob
import json
import os
import re
import sys
import time
import unicodedata
import wave
from pathlib import Path


def ensure_cuda_libs() -> None:
    """Make pip-installed CUDA libs (nvidia-cublas/cudnn) visible to ctranslate2.

    The dynamic loader reads LD_LIBRARY_PATH only at process start, so we set it
    and re-exec ourselves once.
    """
    if os.environ.get("_ORAPHEO_CUDA_LIBS"):
        return
    import site

    dirs = []
    for sp in site.getsitepackages():
        dirs += glob.glob(os.path.join(sp, "nvidia", "*", "lib"))
    if dirs:
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = os.pathsep.join([*dirs, env.get("LD_LIBRARY_PATH", "")])
        env["_ORAPHEO_CUDA_LIBS"] = "1"
        os.execve(sys.executable, [sys.executable, *sys.argv], env)


ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus" / "sentences.json"
AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"


def normalize(text: str) -> list[str]:
    """Lowercase, drop [instructions] and punctuation, split into words."""
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = unicodedata.normalize("NFC", text.lower())
    text = text.replace("’", "'")
    text = re.sub(r"[^\w'\-]+", " ", text)
    text = text.replace("'", "' ").replace("-", " ")
    return text.split()


def wer(ref: list[str], hyp: list[str]) -> float:
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def load_wav(path: Path):
    """16 kHz mono s16 WAV -> float32 numpy array (what the mic pipeline will provide)."""
    import numpy as np

    with wave.open(str(path)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def make_local(args, warmup_file: Path):
    from faster_whisper import WhisperModel

    t0 = time.perf_counter()
    model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
    load_s = time.perf_counter() - t0
    # Warm-up so the first measured item does not pay CUDA initialization.
    list(model.transcribe(load_wav(warmup_file), language="fr")[0])

    def transcribe(path: Path) -> str:
        segments, _ = model.transcribe(
            load_wav(path),
            language="fr",
            beam_size=args.beam_size,
            vad_filter=not args.no_vad,
            condition_on_previous_text=False,
            initial_prompt=args.prompt,
            hotwords=args.hotwords,
        )
        return " ".join(s.text.strip() for s in segments).strip()

    return transcribe, load_s


def make_groq(args):
    """OpenAI-compatible transcription endpoint (Groq). No local VAD: raw audio is sent."""
    import httpx

    key = (ROOT / ".grock-api-key").read_text().strip()
    client = httpx.Client(
        base_url="https://api.groq.com/openai/v1", headers={"Authorization": f"Bearer {key}"}, timeout=60
    )

    def transcribe(path: Path) -> str:
        data = {"model": args.model, "language": "fr", "response_format": "json", "temperature": "0"}
        if args.prompt:
            data["prompt"] = args.prompt
        while True:
            with path.open("rb") as fh:
                r = client.post(
                    "/audio/transcriptions", data=data, files={"file": (path.name, fh, "audio/wav")}
                )
            if r.status_code == 429:  # free-tier rate limit
                wait = float(r.headers.get("retry-after", "5"))
                print(f"  (limite de débit, attente {wait:.0f}s)")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()["text"].strip()

    return transcribe


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=["local", "groq"], default="local")
    parser.add_argument("--model", help="default: large-v3-turbo (local), whisper-large-v3-turbo (groq)")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--compute-type", default="float16")
    parser.add_argument("--beam-size", type=int, default=5)
    parser.add_argument("--no-vad", action="store_true")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--prompt", help="initial_prompt passed to Whisper")
    parser.add_argument("--hotwords", help="hotwords passed to Whisper")
    parser.add_argument("--mode", choices=["dictee", "auto"], help="only items of this mode")
    args = parser.parse_args()

    if args.engine == "local" and args.device == "cuda":
        ensure_cuda_libs()

    items = {it["id"]: it for it in json.loads(CORPUS.read_text(encoding="utf-8"))["items"]}
    files = sorted(AUDIO_DIR.glob("*.wav"))
    if args.only:
        files = [f for f in files if f.stem.rsplit("_take", 1)[0] in args.only]
    if args.mode:
        files = [f for f in files if items[f.stem.rsplit("_take", 1)[0]]["mode"] == args.mode]

    if args.engine == "local":
        args.model = args.model or "large-v3-turbo"
        transcribe, load_s = make_local(args, files[0])
    else:
        args.model = args.model or "whisper-large-v3-turbo"
        transcribe, load_s = make_groq(args), 0.0
    print(
        f"engine={args.engine} model={args.model} beam={args.beam_size} "
        f"vad={not args.no_vad} load={load_s:.1f}s prompt={bool(args.prompt)}\n"
    )

    results = []
    for f in files:
        item = items[f.stem.rsplit("_take", 1)[0]]
        with wave.open(str(f)) as w:
            duration = w.getnframes() / w.getframerate()
        t = time.perf_counter()
        text = transcribe(f)
        elapsed = time.perf_counter() - t
        score = wer(normalize(item["read"]), normalize(text))
        results.append(
            {
                "file": f.name,
                "id": item["id"],
                "duration": duration,
                "latency": elapsed,
                "wer": score,
                "text": text,
            }
        )
        print(f"{f.stem:20s} {duration:5.1f}s → {elapsed:5.2f}s  WER {score:5.0%}  {text}")

    total_audio = sum(r["duration"] for r in results)
    total_time = sum(r["latency"] for r in results)
    mean_wer = sum(r["wer"] for r in results) / len(results)
    print(
        f"\n{len(results)} fichiers, {total_audio:.0f}s d'audio en {total_time:.1f}s "
        f"(RTF {total_time / total_audio:.3f}), latence moyenne {total_time / len(results):.2f}s, "
        f"WER moyen {mean_wer:.1%}"
    )
    if args.out:
        args.out.write_text(
            json.dumps(
                {"config": vars(args) | {"out": str(args.out)}, "load_s": load_s, "results": results},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
