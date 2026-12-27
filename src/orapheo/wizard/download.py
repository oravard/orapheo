"""Models downloaded with their progress, for the guide's window.

huggingface_hub reports through progress bars of its own making (``tqdm_class``): with its fast
transfers (hf_xet), one bar counts what is received, another what is written; otherwise a single
one counts both. The most advanced of a file's bars is followed. Nothing is said here of an
interrupted download: it starts again from the beginning of the file (checked on 26 December
2026), the files already complete being kept.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

SPEED_KNOWN_S = 3.0  # the time left is told after this long
STALLED_S = 20.0  # nothing received for this long: the connection is probably lost

File = tuple[str, str, str | None]  # repository, file, revision


@dataclass(frozen=True)
class Progress:
    done: int = 0  # bytes
    total: int = 0  # 0: not known yet
    stalled: bool = False
    left_s: float | None = None  # at the speed seen so far; None: not known yet

    @property
    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0


class Download:
    """Files of models brought to the cache of Hugging Face, by the calling thread (``run``)."""

    def __init__(self, files: Callable[[], list[File]], clock: Callable[[], float] = time.monotonic) -> None:
        """``files()``: what is needed, asked on the working thread (it may import much)."""
        self._files = files
        self._clock = clock
        self._lock = threading.Lock()
        self._total = 0
        self._complete = 0  # bytes of the files finished
        self._current = 0  # ... received of the one under way
        self._moved_at = clock()
        self._began_at = clock()
        self._running = False

    def progress(self) -> Progress:
        with self._lock:
            now, done = self._clock(), self._complete + self._current
            stalled = self._running and now - self._moved_at > STALLED_S
            left = None
            if self._running and done and (elapsed := now - self._began_at) >= SPEED_KNOWN_S:
                left = (self._total - done) * elapsed / done
            return Progress(done, self._total, stalled, left)

    def run(self) -> None:
        """Download what is missing. Raises when it is impossible (no connection…)."""
        from huggingface_hub import hf_hub_download

        with self._lock:
            self._total = self._complete = self._current = 0
        missing = []
        for repository, file, revision in self._files():
            try:
                hf_hub_download(repository, file, revision=revision, local_files_only=True)
            except Exception:  # not on this computer
                missing.append((repository, file, revision))
        self._moved()
        with self._lock:
            self._running = True
        try:
            sizes = [hf_hub_download(r, f, revision=v, dry_run=True).file_size for r, f, v in missing]
            with self._lock:
                self._total = sum(sizes)
                self._began_at = self._clock()
            for (repository, file, revision), size in zip(missing, sizes, strict=True):
                hf_hub_download(repository, file, revision=revision, tqdm_class=self._bar(size))
                with self._lock:
                    self._complete += size
                    self._current = 0
        finally:
            with self._lock:
                self._running = False

    def _moved(self) -> None:
        with self._lock:
            self._moved_at = self._clock()

    def _received(self, count: int, size: int) -> None:
        with self._lock:
            if count > self._current:
                self._current = min(count, size)
                self._moved_at = self._clock()

    def _bar(self, size: int) -> type:
        """A progress bar's class, never drawn: it only counts, for this file."""
        from tqdm.auto import tqdm

        received = self._received

        class Bar(tqdm):
            def __init__(self, *args, **kwargs) -> None:
                self.count = kwargs.get("initial") or 0
                super().__init__(*args, **{**kwargs, "disable": True})

            def update(self, n=1):
                self.count += n or 0
                received(int(self.count), size)

        return Bar
