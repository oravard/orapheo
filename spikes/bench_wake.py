"""Spike 4.1 — the assistant's name as wake word, with Silero VAD + Whisper (no training).

Reads tests/corpus/wake.json and its recordings (tests/corpus/audio/), then, for each Whisper
prompt variant (none / the name as vocabulary):

- wake: the recording is cut into utterances by the VAD (as in standby); the first seconds of
  each utterance are transcribed and the name is looked for at its start;
- dictation: the whole recording is transcribed with word timestamps; for each name found
  inside the text, the silence before it (the planned guard against a real « Jason » in a
  dictated text);
- hallucinations on silence, room noise and radio (with and without VAD), false wakes on
  radio, and the GPU time spent per second of speech in standby.

Usage:
    uv run python spikes/bench_wake.py [--only ID_PREFIX ...] [--out spikes/results/wake.json]
"""

from __future__ import annotations

import argparse
import difflib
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

CORPUS = ROOT / "tests" / "corpus" / "wake.json"
AUDIO_DIR = ROOT / "tests" / "corpus" / "audio"

NAMES = {"jason": "Jason", "poseidon": "Poséidon", "orpheus": "Orphéus"}
WINDOW_S = 3.0  # standby: seconds transcribed at the start of each utterance
UTTERANCE_GAP_MS = 700  # standby: a silence this long separates two utterances
FUZZY = 0.8  # similarity needed for a fuzzy match of the name


def fold(text: str) -> str:
    """Lowercase letters only, without accents."""
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if c.isalpha())


def words_of(text: str) -> list[str]:
    return [w for w in (fold(t) for t in re.split(r"[\s'’\-]+", text)) if w]


def name_match(tokens: list[str], name: str) -> str | None:
    """How the start of ``tokens`` matches ``name``: "exact", "fuzzy" (one word, or two words
    glued together such as « j'ai son »), or None."""
    target = fold(name)
    if not tokens:
        return None
    if tokens[0] == target:
        return "exact"
    candidates = [tokens[0]] + (["".join(tokens[:2])] if len(tokens) > 1 else [])
    if any(difflib.SequenceMatcher(None, c, target).ratio() >= FUZZY for c in candidates):
        return "fuzzy"
    return None


@dataclass
class Result:
    id: str
    take: int
    prompt: str
    kind: str
    text: str = ""
    utterances: list[str] = field(default_factory=list)
    # name -> "exact#n" / "fuzzy#n": matched at the start of utterance n (n > 0: after a pause)
    wake: dict[str, str] = field(default_factory=dict)
    stt_s: float = 0.0
    speech_s: float = 0.0


class Bench:
    def __init__(self, model: str = "large-v3-turbo", device: str = "auto") -> None:
        self.engine = FasterWhisperEngine(model, device=device)
        self.engine.load()
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        self._vad = get_speech_timestamps
        self._vad_options = VadOptions(
            threshold=0.5, min_speech_duration_ms=100, min_silence_duration_ms=UTTERANCE_GAP_MS,
            speech_pad_ms=300,
        )  # fmt: skip

    def utterances(self, audio: np.ndarray) -> list[tuple[int, int]]:
        found = self._vad(audio, self._vad_options, sampling_rate=SAMPLE_RATE)
        return [(t["start"], t["end"]) for t in found]

    def transcribe(self, audio: np.ndarray, prompt: str | None, *,
                   beam: int = 5) -> tuple[str, float]:  # fmt: skip
        t0 = time.perf_counter()
        segments, _ = self.engine._model.transcribe(
            audio, language="fr", beam_size=beam, vad_filter=False, condition_on_previous_text=False,
            initial_prompt=prompt,
        )  # fmt: skip
        return " ".join(s.text.strip() for s in segments).strip(), time.perf_counter() - t0


PROMPTS = {"none": None, "name": "{name}.", "ctx": "{name}, ouvre le dossier Documents."}


def prompts_for(item_id: str, keys: list[str]) -> dict[str, str | None]:
    """Prompt variants: none, the name being tested as vocabulary, the name in a command."""
    key = next((k for k in NAMES if f"-{k}" in item_id), "jason")
    return {k: (PROMPTS[k].format(name=NAMES[key]) if PROMPTS[k] else None) for k in keys}


def run_item(bench: Bench, item: dict, take: int, audio: np.ndarray, prompt_key: str,
             prompt: str | None, *, beam: int, window: float) -> Result:  # fmt: skip
    res = Result(item["id"], take, prompt_key, item["category"])
    # Standby: each utterance's first seconds.
    for n, (start, end) in enumerate(bench.utterances(audio)):
        clip = audio[start : min(end, start + int(window * SAMPLE_RATE))]
        text, dt = bench.transcribe(clip, prompt, beam=beam)
        res.utterances.append(f"{n}@{start / SAMPLE_RATE:.1f}s: {text}")
        res.stt_s += dt
        res.speech_s += len(clip) / SAMPLE_RATE
        tokens = words_of(text)
        for key, name in NAMES.items():
            m = name_match(tokens, name)
            if m and res.wake.get(key) != "exact":
                res.wake[key] = f"{m}#{n}"  # n > 0: after a pause, inside a dictation
    if not item["id"].startswith("radio"):  # the whole recording, for reference
        res.text, _ = bench.transcribe(audio, prompt)
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*", default=[], help="item id prefixes")
    parser.add_argument(
        "--corpus", type=Path, default=CORPUS, help="sentences file (wake.json, wake_far.json)"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "spikes" / "results" / "wake.json")
    parser.add_argument("--prompts", nargs="*", default=["none", "name"], choices=list(PROMPTS))
    parser.add_argument("--beam", type=int, default=5, help="beam size in standby")
    parser.add_argument("--window", type=float, default=WINDOW_S, help="seconds transcribed in standby")
    parser.add_argument("--quiet", action="store_true", help="only the summary")
    parser.add_argument("--model", default="large-v3-turbo", help="Whisper model used in standby")
    parser.add_argument("--device", default="auto", help="auto | cuda | cpu")
    args = parser.parse_args()

    items = json.loads(args.corpus.read_text(encoding="utf-8"))["items"]
    if args.only:
        items = [it for it in items if any(it["id"].startswith(p) for p in args.only)]
    t0 = time.perf_counter()
    bench = Bench(args.model, args.device)
    print(f"Whisper chargé en {time.perf_counter() - t0:.1f} s\n")

    results: list[Result] = []
    raw_silence: dict[str, str] = {}
    for item in items:
        for take in range(1, item.get("takes", 2) + 1):
            path = AUDIO_DIR / f"{item['id']}_take{take}.wav"
            if not path.exists():
                print(f"(absent) {path.name}")
                continue
            audio = read_wav(path)
            for prompt_key, prompt in prompts_for(item["id"], args.prompts).items():
                res = run_item(bench, item, take, audio, prompt_key, prompt, beam=args.beam,
                               window=args.window)  # fmt: skip
                results.append(res)
                if args.quiet:
                    continue
                wake = " ".join(f"{k}:{v}" for k, v in res.wake.items()) or "—"
                print(f"{item['id']:<22} t{take} {prompt_key:<4} réveil={wake:<18} « {res.text} »")
                if not item["id"].startswith("radio"):
                    for u in res.utterances:
                        print(f"{'':<34}· {u}")
                if item["category"] == "silence et bruit" and not item["id"].startswith("radio"):
                    raw, _ = bench.transcribe(audio[: 30 * SAMPLE_RATE], prompt)  # no VAD
                    raw_silence[f"{item['id']}/{prompt_key}"] = raw
                    print(f"{'':<22}         sans VAD (30 premières s) : « {raw} »")

    # Summary per prompt: wakes on the name at the start of the first utterance (standby) and
    # after a pause (dictation); false wakes on the other items.
    print("\nSynthèse (réveil en tête / après une pause dans une dictée / faux réveils) :")
    for pk in args.prompts:
        rs = [r for r in results if r.prompt == pk]

        def ok(r: Result, key: str, first: bool) -> bool:
            v = r.wake.get(key) or ""
            return bool(v) and ((v.endswith("#0")) == first)

        lines = []
        for key in NAMES:
            heads = [r for r in rs if r.id.startswith(f"wake-{key}") and not r.id.endswith("dict")]
            dicts = [r for r in rs if r.id.startswith(f"wake-{key}") and r.id.endswith("dict")]
            heads += [r for r in rs if r.id.startswith("turn") and key == "jason"]
            lines.append(
                f"{key} {sum(ok(r, key, True) for r in heads)}/{len(heads)}"
                f" · {sum(ok(r, key, False) for r in dicts)}/{len(dicts)}"
            )
        false = [r for r in rs if not r.id.startswith(("wake", "turn")) and any(r.wake.values())]
        print(
            f"  {pk:<5} "
            + " ; ".join(lines)
            + f" ; faux réveils {len(false)}"
            + (" (" + ", ".join(f"{r.id}:{r.wake}" for r in false) + ")" if false else "")
        )

    # Radio: false wakes and GPU load.
    print("\nRadio (veille) :")
    for res in results:
        if res.id.startswith("radio"):
            n = len(res.utterances)
            print(f"  amorce {res.prompt}: {n} phrases, réveils {res.wake or 'aucun'} ; "
                  f"{res.stt_s:.1f} s de calcul pour {res.speech_s:.0f} s de parole analysée "
                  f"({res.stt_s / max(res.speech_s, 1e-9) * 100:.1f} %)")  # fmt: skip
            for u in res.utterances:
                tokens = words_of(u)
                for key, name in NAMES.items():
                    m = name_match(tokens, name)
                    if m:
                        print(f"    faux réveil {key} ({m}) : « {u} »")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"results": [asdict(r) for r in results], "raw_silence": raw_silence},
                   ensure_ascii=False, indent=1),
        encoding="utf-8",
    )  # fmt: skip
    print(f"\nRésultats : {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
