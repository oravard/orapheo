"""The end of a hands-free request: is the sentence finished? (SPEC.md §4.4, spike 4.2)

A silence alone never ends a request: at every pause, two cues on what has been heard so far
set the silence still needed before sending it:

- **intonation**: Smart Turn v3 (Pipecat, BSD-2 licence, 8.7 MB ONNX model on the processor,
  ~40 ms), the probability that the speaker has finished (falling voice) rather than hesitating
  (suspended voice);
- **text**: a transcription ending with « … » or a word no sentence ends with (« euh »,
  « de », « pour », « que »…) is not finished. Not a final comma: Whisper sometimes ends a
  finished request with one (« Jason ouvre le navigateur, »).

Both say finished: a short silence (1 s); one doubts: 2.5 s; both: 5 s. A natural ending
(« s'il te plaît », « merci », « vas-y ») sends the request at once. Without the Smart Turn
model (not downloadable, offline), the text alone decides, never with the shortest silence.
On the recorded corpus: no request cut early once the catch-back is counted, 1.2 s on average
after the true end (1.5 s and 12 cuts out of 48 with a fixed silence).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from aivoicecontrol.audio.wav import SAMPLE_RATE
from aivoicecontrol.i18n import LanguageRules
from aivoicecontrol.wake.names import starts_with_name, strip_name, tokens

log = logging.getLogger(__name__)

REPO = "pipecat-ai/smart-turn-v3"
FILENAME = "smart-turn-v3.2-cpu.onnx"
REVISION = "f766f81d3cfdf7737ac64aad813d91bbfd56bf93"  # pinned: the model checked in spike 4.2
WINDOW = 8 * SAMPLE_RATE  # Smart Turn looks at the last 8 seconds


@dataclass
class TurnOptions:
    finished_s: float = 1.0  # silence when the sentence looks finished
    doubt_s: float = 2.5  # ... when one cue doubts
    unfinished_s: float = 5.0  # ... when both do
    natural_s: float = 0.3  # after « s'il te plaît », « merci »…
    threshold: float = 0.5  # Smart Turn probability below which the speaker is not done


class SmartTurn:
    """Smart Turn v3: probability that the speaker has finished, from the sound."""

    def __init__(self) -> None:
        self._session = None
        self._features = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime as ort
            from faster_whisper.feature_extractor import FeatureExtractor

            path = _model_path()
            options = ort.SessionOptions()
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.inter_op_num_threads = 1
            options.intra_op_num_threads = 1
            self._session = ort.InferenceSession(
                path, sess_options=options, providers=["CPUExecutionProvider"]
            )
            # The inputs of transformers' WhisperFeatureExtractor (identical, spike 4.2).
            self._features = FeatureExtractor(feature_size=80, chunk_length=8)

    def __call__(self, audio: np.ndarray) -> float:
        self.load()
        audio = np.asarray(audio, dtype=np.float32)[-WINDOW:]
        audio = np.pad(audio, (WINDOW - len(audio), 0))
        audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
        features = self._features(audio, padding=0)[None].astype(np.float32)
        out = self._session.run(None, {"input_features": features})[0]
        return float(np.asarray(out).reshape(-1)[0])


def _model_path() -> str:
    from huggingface_hub import hf_hub_download

    try:  # cached: no network access at all
        return hf_hub_download(REPO, FILENAME, revision=REVISION, local_files_only=True)
    except Exception:
        log.info("Smart Turn model not cached: downloading it (8.7 MB)")
        return hf_hub_download(REPO, FILENAME, revision=REVISION)


def unfinished(text: str, rules: LanguageRules) -> bool:
    """The transcription stops in the middle of a sentence."""
    text = text.strip()
    if not text or text.endswith(("…", "...")):  # Whisper's way of saying « more to come »
        return bool(text)
    last = text.split()[-1]
    if "-" in last.strip("-") and tokens(last)[-1] not in rules.fillers:
        return False  # « ouvre-le », « vas-y »: a verb and its pronoun end a sentence
    words = tokens(text)
    return bool(words) and words[-1] in rules.unfinished_endings


def natural_ending(text: str, rules: LanguageRules) -> bool:
    """The request ends with « s'il te plaît », « merci »…: sent at once."""
    words = tokens(text)
    for ending in rules.natural_endings:
        wanted = tokens(ending)
        if wanted and words[-len(wanted) :] == wanted and len(words) > len(wanted):
            return True
    return False


class TurnJudge:
    """Silence still needed before sending a request paused after ``audio``."""

    def __init__(
        self,
        transcribe: Callable[[np.ndarray], str],
        rules: LanguageRules,
        *,
        intonation: Callable[[np.ndarray], float] | None = None,
        options: TurnOptions | None = None,
        name: str = "",
    ) -> None:
        """``transcribe``: what has been said (Whisper on this computer); ``intonation``:
        Smart Turn's probability (None: the text alone); ``name``: the assistant's."""
        self.transcribe = transcribe
        self.name = name
        self.rules = rules
        self.intonation = intonation
        self.options = options or TurnOptions()
        self.last_text = ""  # heard at the last pause

    def __call__(self, audio: np.ndarray) -> float | None:
        """None: only the name has been said (standby then waits for the request)."""
        o = self.options
        text = self.transcribe(audio)
        self.last_text = text  # (a streaming dictation may start: « Jason, dictée »)
        if self.name and starts_with_name(text, self.name) and not strip_name(text, self.name).strip():
            log.info("Pause: « %s », the name alone", text)
            return None
        if natural_ending(text, self.rules):
            log.info("Pause: « %s », natural ending", text)
            return o.natural_s
        doubts = int(unfinished(text, self.rules))
        finished = None
        if self.intonation is not None:
            try:
                finished = self.intonation(audio)
            except Exception:
                log.exception("Smart Turn unavailable: the text alone decides")
                self.intonation = None
        if finished is None:
            doubts += 1  # the text alone is less sure: never the shortest silence
        else:
            doubts += int(finished < o.threshold)
        needed = (o.finished_s, o.doubt_s, o.unfinished_s)[doubts]
        log.info(
            "Pause: « %s », intonation %s → %.1f s of silence to send it",
            text,
            "?" if finished is None else f"{finished:.2f}",
            needed,
        )
        return needed
