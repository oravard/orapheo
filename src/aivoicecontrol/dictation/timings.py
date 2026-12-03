"""Latency log: one CSV line per typed dictation, to measure latencies in daily use.

Only durations and sizes are recorded, never the dictated text. Default location:
``<user state dir>/aivoicecontrol/latency.csv`` (``~/.local/state/aivoicecontrol/`` on Linux).
"""

from __future__ import annotations

import csv
import logging
import statistics
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from platformdirs import user_state_path

from aivoicecontrol.dictation.pipeline import Stage, Status

log = logging.getLogger(__name__)

FIELDS = ["time", "engine", "audio_s", "speech_s", "vad_s", "stt_s", "type_s", "latency_s", "chars"]
DURATIONS = ["vad_s", "stt_s", "type_s", "latency_s"]


def default_log_path() -> Path:
    return user_state_path("aivoicecontrol") / "latency.csv"


class TimingLog:
    def __init__(self, engine: str, path: Path | None = None) -> None:
        self.engine = engine
        self.path = path or default_log_path()
        self._lock = threading.Lock()

    def record(self, status: Status) -> None:
        """Append a typed dictation's timings. Never raises: the log is not essential."""
        if status.stage is not Stage.TYPED:
            return
        row = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "engine": self.engine,
            "chars": len(status.text),
        }
        for name in ("audio_s", "speech_s", *DURATIONS):
            row[name] = f"{getattr(status, name):.3f}"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                new = not self.path.exists()
                with self.path.open("a", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, FIELDS)
                    if new:
                        writer.writeheader()
                    writer.writerow(row)
        except OSError as exc:
            log.warning("Latency log not written (%s): %s", self.path, exc)


# --- statistics ---------------------------------------------------------------------------

# Dictation length classes (seconds of speech kept by the VAD)
SPEECH_CLASSES = [(0.0, 3.0, "< 3 s"), (3.0, 10.0, "3-10 s"), (10.0, float("inf"), "> 10 s")]


@dataclass
class Summary:
    engine: str
    speech: str  # length class
    count: int
    median: dict[str, float]  # duration name -> median
    p90_latency: float


def _p90(values: list[float]) -> float:
    if len(values) < 2:
        return values[0]
    return statistics.quantiles(values, n=10, method="inclusive")[-1]


def read_log(path: Path | None = None) -> list[dict[str, str]]:
    path = path or default_log_path()
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def summarize(rows: list[dict[str, str]]) -> list[Summary]:
    """Median of each stage and 90th percentile of the total, per engine and dictation length."""
    groups: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in rows:
        try:
            speech = float(row["speech_s"])
        except (KeyError, ValueError):
            continue
        label = next(label for low, high, label in SPEECH_CLASSES if low <= speech < high)
        groups.setdefault((row["engine"], label), []).append(row)
    order = [label for _, _, label in SPEECH_CLASSES]
    result = []
    for (engine, label), group in sorted(groups.items(), key=lambda kv: (kv[0][0], order.index(kv[0][1]))):
        values = {name: [float(r[name]) for r in group] for name in DURATIONS}
        result.append(
            Summary(
                engine,
                label,
                len(group),
                {name: statistics.median(v) for name, v in values.items()},
                _p90(values["latency_s"]),
            )
        )
    return result
