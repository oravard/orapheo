"""Tests of the settings window: the microphone (a level meter, a sentence heard back and
transcribed) and the voice of the answers (a sentence read aloud).

The microphone tested is the one chosen in the list, saved or not; so is the voice. Nothing
is kept: the sentence recorded stays in memory until the window closes.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator

import numpy as np
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from orapheo.audio import level
from orapheo.audio.level import FLOOR_DB, GOOD_ZONE, LevelMeter, Reading
from orapheo.translations import N_, tr

log = logging.getLogger(__name__)

METER_MIN_DB = -70.0  # left end of the meter
REFRESH_MS = 50
SENTENCE_MAX_S = 8.0
SENTENCE_HINT = N_("« Jason, ouvre le dossier Documents et cherche le rapport de mars. »")
VOICE_LOAD_S = 90.0  # the local voice is downloaded the first time


def _x(db: float, width: float) -> float:
    return max(0.0, min(1.0, (db - METER_MIN_DB) / -METER_MIN_DB)) * width


class LevelBar(QWidget):
    """The level of the last block, the peak held a moment, the room's noise (grey line), the
    zone where a voice is best (green) and the saturation (red end)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.reading: Reading | None = None
        self.setMinimumHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            tr(
                "De {floor} dB (silence) à 0 dB (le plus fort possible). Zone verte : niveau "
                "conseillé quand vous parlez. Trait gris : bruit de la pièce. Bout rouge : saturation."
            ).format(floor=f"{METER_MIN_DB:.0f}")
        )

    def set_reading(self, reading: Reading | None) -> None:
        self.reading = reading
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        w, h = rect.width(), rect.height()
        painter.setPen(palette.color(QPalette.ColorRole.Mid))
        painter.setBrush(palette.color(QPalette.ColorRole.Base))
        painter.drawRoundedRect(rect, 4, 4)
        good = QColor(46, 160, 67, 60)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(good)
        painter.drawRect(
            QRectF(
                rect.x() + _x(GOOD_ZONE[0], w), rect.y() + 1, _x(GOOD_ZONE[1], w) - _x(GOOD_ZONE[0], w), h - 2
            )
        )
        painter.setBrush(QColor(218, 54, 51, 90))
        painter.drawRect(QRectF(rect.x() + _x(-1.0, w), rect.y() + 1, w - _x(-1.0, w), h - 2))
        r = self.reading
        if r is None:
            return
        if r.level_db > FLOOR_DB:
            color = palette.color(QPalette.ColorRole.Highlight)
            if r.verdict == level.CLIPPING:
                color = QColor(218, 54, 51)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(rect.x() + 1, rect.y() + 4, max(0.0, _x(r.level_db, w) - 2), h - 8), 2, 2
            )
        if r.peak_db > FLOOR_DB:
            painter.setPen(palette.color(QPalette.ColorRole.Text))
            x = rect.x() + _x(r.peak_db, w)
            painter.drawLine(int(x), int(rect.y() + 2), int(x), int(rect.bottom() - 2))
        if r.noise_db is not None:
            pen = painter.pen()
            pen.setColor(palette.color(QPalette.ColorRole.PlaceholderText))
            pen.setWidth(2)
            painter.setPen(pen)
            x = rect.x() + _x(r.noise_db, w)
            painter.drawLine(int(x), int(rect.y() + 2), int(x), int(rect.bottom() - 2))


def play_back(audio: np.ndarray, rate: int, output: str | None) -> None:
    """What the microphone recorded, heard back (returns at once)."""
    import sounddevice as sd

    from orapheo.audio.devices import find_output

    device = find_output(output)
    try:
        sd.play(audio, rate, device=device)
    except Exception:  # the output refuses this rate: the usual one of PipeWire
        from orapheo.audio.wav import resample

        sd.play(resample(audio, rate, 48000), 48000, device=device)


class _Signals(QObject):
    transcribed = Signal(object)  # text, or an Exception


class MicTester(QWidget):
    """« Tester le micro »: shown under the microphone list of the « Écoute » tab."""

    def __init__(
        self,
        device: Callable[[], str | None],
        *,
        on_listening: Callable[[bool], None] | None = None,
        transcribe: Callable[[np.ndarray], str] | None = None,
        output_device: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """``device()``: the microphone chosen; ``on_listening(True/False)``: the test starts or
        ends (the hands-free listening pauses meanwhile); ``transcribe(audio at 16 kHz)``: the
        dictation's transcription, None when the assistant is not running."""
        super().__init__(parent)
        self._device = device
        self._on_listening = on_listening
        self._transcribe = transcribe
        self._output_device = output_device
        self.meter = LevelMeter()
        self._recorder = None
        self._lock = threading.Lock()
        self._sentence: list[np.ndarray] | None = None  # recording a sentence
        self._sentence_started = 0.0
        self._rate = 16000
        self.sentence: np.ndarray | None = None  # the last one, at ``sentence_rate``
        self.sentence_rate = 16000
        self._signals = _Signals()
        self._signals.transcribed.connect(self._transcribed)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._refresh)

        self.toggle = QPushButton(tr("Tester le micro"))
        self.toggle.setAutoDefault(False)
        self.toggle.clicked.connect(self._toggle)
        self.bar = LevelBar()
        self.status = QLabel(tr("Montre le niveau du micro choisi, et ce que la transcription en comprend."))
        self.status.setWordWrap(True)
        self.record = QPushButton(tr("Enregistrer une phrase"))
        self.record.setAutoDefault(False)
        self.record.setToolTip(
            tr("Jusqu'à {seconds} s ; dites par exemple {sentence}").format(
                seconds=f"{SENTENCE_MAX_S:.0f}", sentence=tr(SENTENCE_HINT)
            )
        )
        self.record.clicked.connect(self._toggle_sentence)
        self.play = QPushButton(tr("Réécouter"))
        self.play.setAutoDefault(False)
        self.play.clicked.connect(self._play)
        self.heard = QLabel()
        self.heard.setWordWrap(True)
        self.heard.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        top = QHBoxLayout()
        top.addWidget(self.toggle)
        top.addWidget(self.bar, 1)
        sentence = QHBoxLayout()
        sentence.addWidget(self.record)
        sentence.addWidget(self.play)
        sentence.addStretch()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top)
        layout.addWidget(self.status)
        layout.addLayout(sentence)
        layout.addWidget(self.heard)
        self._show_idle()

    @property
    def running(self) -> bool:
        return self._recorder is not None

    # --- meter ---------------------------------------------------------------------------

    def _toggle(self) -> None:
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        from orapheo.audio.capture import CaptureError, Recorder

        if self.running:
            return
        self.meter.reset()
        recorder = Recorder(self._device(), keep_open=True, watchdog=False)
        recorder.set_listener(self._audio)
        if self._on_listening is not None:
            self._on_listening(True)
        try:
            recorder.open()
        except CaptureError as exc:
            if self._on_listening is not None:
                self._on_listening(False)
            self.status.setText(tr("Micro impossible à ouvrir : {error}").format(error=exc))
            return
        self._recorder = recorder
        self.toggle.setText(tr("Arrêter le test"))
        self.record.setEnabled(True)
        self.bar.setEnabled(True)
        self._timer.start()

    def stop(self) -> None:
        """End the test (the window closes, another test starts…); the sentence is kept."""
        recorder, self._recorder = self._recorder, None
        self._timer.stop()
        with self._lock:
            self._sentence = None
        if recorder is None:
            return
        recorder.set_listener(None)
        recorder.close()
        if self._on_listening is not None:
            self._on_listening(False)
        self._show_idle()

    def restart(self) -> None:
        """Another microphone chosen: the test goes on with it."""
        if self.running:
            self.stop()
            self.start()

    def _show_idle(self) -> None:
        self.toggle.setText(tr("Tester le micro"))
        self.bar.set_reading(None)
        self.bar.setEnabled(False)
        self.record.setText(tr("Enregistrer une phrase"))
        self.record.setEnabled(False)
        self.play.setEnabled(self.sentence is not None)

    def _audio(self, chunk: np.ndarray, sample_rate: int) -> None:  # audio thread
        self.meter.feed(chunk, sample_rate)
        with self._lock:
            self._rate = sample_rate
            if self._sentence is not None:
                self._sentence.append(chunk)

    def _refresh(self) -> None:
        reading = self.meter.read()
        self.bar.set_reading(reading)
        self.status.setText(reading.message)
        if self._sentence is not None:
            left = SENTENCE_MAX_S - (time.monotonic() - self._sentence_started)
            self.record.setText(tr("Arrêter ({seconds} s)").format(seconds=max(0, int(left + 0.99))))
            if left <= 0:
                self._end_sentence()

    # --- a sentence, heard back and transcribed ---------------------------------------------

    def _toggle_sentence(self) -> None:
        if self._sentence is None:
            with self._lock:
                self._sentence = []
            self._sentence_started = time.monotonic()
            self.play.setEnabled(False)
            self.heard.setText(tr("Parlez, par exemple : {sentence}").format(sentence=tr(SENTENCE_HINT)))
        else:
            self._end_sentence()

    def _end_sentence(self) -> None:
        with self._lock:
            chunks, self._sentence = self._sentence, None
            rate = self._rate
        self.record.setText(tr("Enregistrer une phrase"))
        if not chunks:
            self.heard.setText(tr("Rien n'a été reçu du micro."))
            return
        self.sentence, self.sentence_rate = np.concatenate(chunks), rate
        self.play.setEnabled(True)
        if self._transcribe is None:
            self.heard.setText(
                tr("Phrase enregistrée. (La transcription demande que l'assistant soit lancé.)")
            )
            return
        self.heard.setText(tr("Transcription…"))
        threading.Thread(
            target=self._run_transcription, args=(self.sentence, rate), name="mic-test-stt", daemon=True
        ).start()

    def _run_transcription(self, audio: np.ndarray, rate: int) -> None:
        from orapheo.audio.wav import SAMPLE_RATE, resample

        try:
            if rate != SAMPLE_RATE:
                audio = resample(audio, rate, SAMPLE_RATE)
            result: object = self._transcribe(audio) if self._transcribe is not None else ""
        except Exception as exc:
            result = exc
        self._signals.transcribed.emit(result)

    def _transcribed(self, result: object) -> None:
        if isinstance(result, Exception):
            self.heard.setText(tr("Transcription impossible : {error}").format(error=result))
        elif not result:
            self.heard.setText(
                tr("La transcription n'a entendu aucune parole : parlez plus fort ou plus près.")
            )
        else:
            self.heard.setText(tr("La transcription a compris : « {text} »").format(text=result))

    def _play(self) -> None:
        if self.sentence is None:
            return
        try:
            play_back(self.sentence, self.sentence_rate, self._output_device)
        except Exception as exc:
            self.heard.setText(tr("Lecture impossible : {error}").format(error=exc))


class _Reporting:
    """A speech engine whose errors while reading are kept for the window."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.label = getattr(engine, "label", "")
        self.error = ""

    @property
    def sample_rate(self) -> int:
        return self.engine.sample_rate

    def load(self) -> None:
        self.engine.load()

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        try:
            yield from self.engine.stream(text, stop)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            raise

    def close(self) -> None:
        if (close := getattr(self.engine, "close", None)) is not None:
            close()


class VoiceTester(QWidget):
    """« Tester la voix »: the voice chosen in the list reads a sentence like an answer."""

    finished = Signal()  # read, or not

    def __init__(
        self, settings: Callable[[], tuple[object, str | None]], parent: QWidget | None = None
    ) -> None:
        """``settings()``: (the configuration as shown in the window, the key typed for the
        chosen voice: Azure's, or the language model's for OpenRouter)."""
        super().__init__(parent)
        self._settings = settings
        self._speakers: dict[tuple, tuple[object, _Reporting]] = {}  # loaded voices, kept while open
        self._current: tuple[object, _Reporting] | None = None
        self._said = False
        self._asked_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._follow)
        self.button = QPushButton(tr("Tester la voix"))
        self.button.setAutoDefault(False)
        self.button.clicked.connect(self.test)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        layout.addWidget(self.status, 1)

    def test(self) -> None:
        from orapheo.tts import preview_speaker

        config, key = self._settings()
        tts = config.tts
        ident = (
            tts.voice,
            tts.azure_region,
            config.llm.api_base_url,
            key,
            config.language,
            tts.output_device,
        )
        if ident not in self._speakers:
            speaker = preview_speaker(config, key)
            engine = _Reporting(speaker.engine)
            speaker.engine = engine
            speaker.start()
            self._speakers[ident] = (speaker, engine)
        self._current = self._speakers[ident]
        speaker, engine = self._current
        engine.error = ""
        self._said = False
        self._asked_at = time.monotonic()
        self.button.setEnabled(False)
        self.status.setText(tr("Chargement de la voix…") if not speaker.ready.is_set() else tr("Lecture…"))
        self._timer.start()

    def _follow(self) -> None:
        from orapheo.tts import sample_sentence

        if self._current is None:
            return
        speaker, engine = self._current
        if not speaker.ready.is_set():
            if time.monotonic() - self._asked_at > VOICE_LOAD_S:
                self._done(tr("La voix ne s'est pas chargée à temps."))
            return
        if speaker.error:
            self._speakers = {k: v for k, v in self._speakers.items() if v is not self._current}
            self._done(tr("Voix indisponible : {error}").format(error=speaker.error))
            return
        if not self._said:
            config, _ = self._settings()
            speaker.say(sample_sentence(config.language))
            self._said = True
            self.status.setText(tr("Lecture…"))
            return
        if speaker.busy:
            return
        if engine.error:
            self._done(tr("Échec de la lecture : {error}").format(error=engine.error))
        else:
            self._done(tr("✓ Phrase lue. Elle ne vous plaît pas ? Choisissez une autre voix et réessayez."))

    def _done(self, message: str) -> None:
        self._timer.stop()
        self._current = None
        self.status.setText(message)
        self.button.setEnabled(True)
        self.finished.emit()

    def stop(self) -> None:
        """Hush: something else speaks."""
        if self._current is not None:
            self._current[0].stop()
            self._timer.stop()
            self._current = None
            self.status.setText("")
            self.button.setEnabled(True)

    def close_voices(self) -> None:
        """The window closes: the voices loaded for the test are released (in the background:
        a voice still loading would hold the window)."""
        self._timer.stop()
        speakers, self._speakers = [s for s, _ in self._speakers.values()], {}
        if speakers:
            threading.Thread(
                target=lambda: [s.close() for s in speakers], name="voice-test-close", daemon=True
            ).start()
