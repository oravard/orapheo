"""Push-to-talk service: dictation, and voice commands for the agent, built from the configuration.

Two keys share the microphone, one capture at a time: the dictation key types the text, the
command key hands the request to the agent (:class:`AgentRunner`, on its own thread).
In hands-free mode, a :class:`WakeListener` also hands requests to the agent when they start
with the assistant's name; a key press always comes first.

Streaming dictation (the text typed while speaking, dictation/stream.py) starts by voice
(« Jason, dictée », in the listener) or by a double tap on the dictation key (a
:class:`StreamFeeder` then takes the microphone's audio, hands-free mode on or off); a tap on
either key ends it, the sentence in progress typed.

Shared by the command line (``orapheo run``) and the tray application. Lifecycle::

    service = DictationService(config, on_status)
    service.load()    # slow: model loading (download on first use), microphone warm-up
    service.start()   # listen to the hotkey
    ...
    service.stop()

A new configuration means a new service; the loaded engine can be handed over when the
transcription settings did not change (:func:`engine_reusable`).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import itertools
import logging
import re
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.config import Config, key_label
from orapheo.dictation.pipeline import DictationPipeline, Stage, Status, StatusCallback
from orapheo.dictation.postprocess import DictationFormatter, Punctuation
from orapheo.dictation.timings import TimingLog
from orapheo.i18n import get_rules
from orapheo.stt.base import SttEngine
from orapheo.stt.gpu_state import GpuWatch, has_powerd
from orapheo.wake.names import is_phrase, name_prompt

if TYPE_CHECKING:
    import numpy as np

    from orapheo.agent.agent import AgentResult, EventCallback
    from orapheo.agent.runner import AgentRunner, ConfirmRequest
    from orapheo.agent.ticket import Ticket
    from orapheo.dictation.stream import DictationEnd, Piece, StreamFeeder, StreamingDictation
    from orapheo.tts import Speaker
    from orapheo.wake.listener import WakeEvent, WakeListener

from orapheo.translations import tr

log = logging.getLogger(__name__)

# The command key (Right Shift) is also pressed to type capitals: the microphone only opens
# once it has been held this long alone, so typing never opens it. Speech starts later anyway.
COMMAND_START_DELAY_S = 0.2
# A spoken confirmation (SPEC.md §6.2): time to answer once the question is read; the window
# stays open afterwards for a click.
ANSWER_TIMEOUT_S = 15.0
ANSWER_TRIES = 2  # not understood: asked once more, then refused
# A spoken yes counts only if Whisper is this sure of it: on a short noise passing Silero, it
# wrote the prompt's « D'accord. » or « Oui. » (about -0.8; real answers: -0.2 to -0.6).
YES_MIN_CONFIDENCE = -0.7
# A double tap this soon after a key press ended a streaming dictation does not start another
# one: the press that stopped it was the double tap's first tap.
RESTART_AFTER_STOP_S = 1.0
AGENT_DICTATION_START_S = 30.0  # « que je vais te dicter », then nothing said: given up
# A scheduled task speaks while the user dictates or a request is under way: tried again later.
ANNOUNCE_RETRY_S = 2.0
# Whisper models no bigger than « small », the one looking for the name otherwise: a local
# dictation with one of them looks for the name itself
SMALL_MODELS = ("tiny", "tiny.en", "base", "base.en", "small", "small.en")


@dataclass
class Question:
    """An action awaiting the user's confirmation, asked aloud as well as in a window."""

    future: concurrent.futures.Future
    text: str
    tries: int = 0
    by_voice: bool = False  # answered by voice (not a click): its reading needs no stopping
    action: Any = None  # the agent's Action asked about: each spoken answer noted in it (journal)


SPOKEN_STEPS = 4  # a longer plan is said in part (the window shows it all)
# The folders before a name: only the name is said (« ~/Documents/Essais assistant/TP 4 »: « TP 4 »)
FOLDERS = re.compile(r"(?:(?<=[\s«“\"'(])|^)(?:~/(?:[^/«»“”,;\n]+/)*|/(?:[^/«»“”,;\n]+/)+)")
EXTENSION = re.compile(r"\.(?!pdf\b)[a-z0-9]{2,4}\b(?=\s*(?:»|”|,|;|$|\s))", re.IGNORECASE)
# What is deleted is said in full (« rapport.odt », not « rapport »): the user must know which
DELETING = re.compile(r"\b(?:supprim|effac|corbeille|détrui|delet|trash|remov)", re.IGNORECASE)


def for_speech(text: str) -> str:
    """A question shortened to be heard: folders, extensions (but pdf, and of what is deleted)
    and braces left out."""
    text = FOLDERS.sub("", text)
    if not DELETING.search(text):
        text = EXTENSION.sub("", text)
    return re.sub(r"\{([^{}]+)\}", r"\1", text)


def _steps_for_speech(steps) -> list[str]:
    """Each step shortened on its own: a deletion among them keeps its extension."""
    return [for_speech(str(step)) for step in steps]


def confirm_sentence(rules, action, label: str) -> str:
    """The question read aloud: a planned request is asked once, for its whole plan; a macro
    by its name only (the user made it). Asked by a fallback model: said first."""
    sentence = for_speech(_confirm_sentence(rules, action, label))
    return rules.fallback_question.format(question=sentence) if action.fallback else sentence


def _confirm_sentence(rules, action, label: str) -> str:
    from orapheo.agent.plan import PLAN_TOOL, Plan

    args = action.arguments or {}
    if action.tool == PLAN_TOOL and args.get("steps"):
        plan = Plan.of_lines(_steps_for_speech(args["steps"])).spoken(SPOKEN_STEPS)
        if args.get("need"):
            return rules.plan_need_question.format(need=args["need"], plan=plan)
        if args.get("macro"):
            values = args.get("values") or {}
            said = "".join(f", {k} {v}" for k, v in values.items() if str(v).strip())
            return rules.macro_question.format(name=args["macro"], values=said)
        return rules.plan_question.format(plan=plan)
    if action.tool == "save_macro" and args.get("name") and args.get("steps"):
        plan = Plan.of_lines(_steps_for_speech(args["steps"])).spoken(SPOKEN_STEPS)
        asked = rules.macro_replace_question if args.get("replaces") else rules.macro_save_question
        return asked.format(name=args["name"], plan=plan)
    if action.tool == "save_quick_command" and args.get("name") and args.get("steps"):
        plan = Plan.of_lines(_steps_for_speech(args["steps"])).spoken(SPOKEN_STEPS)
        asked = rules.quick_replace_question if args.get("replaces") else rules.quick_save_question
        return asked.format(name=args["name"], plan=plan)
    if action.tool == "delete_macro" and args.get("name") and args.get("quick"):
        return rules.quick_delete_question.format(name=args["name"])
    if action.tool == "delete_macro" and args.get("name"):
        return rules.macro_delete_question.format(name=args["name"])
    asked = rules.click_question if action.by_click else rules.confirm_question
    return asked.format(action=label[:1].upper() + label[1:])


def make_formatter(config: Config) -> DictationFormatter:
    d = config.dictation
    return DictationFormatter(
        config.language,
        d.punctuation,
        d.vocabulary,
        replacements=d.replacements,
        nonbreaking_spaces=d.nonbreaking_spaces,
        typographic_apostrophe=d.typographic_apostrophe,
    )


def engine_reusable(old: Config, new: Config) -> bool:
    """True when a loaded engine still matches the new configuration."""
    return old.stt == new.stt and old.language == new.language


class DictationService:
    def __init__(
        self,
        config: Config,
        on_status: StatusCallback,
        *,
        engine: SttEngine | None = None,
        confirm: ConfirmRequest | None = None,
        on_agent_event: EventCallback | None = None,
    ) -> None:
        """``confirm`` asks the user about agent actions needing a confirmation (refused without it);
        ``on_agent_event`` follows the agent's tool calls."""
        self.config = config
        self.on_status = on_status
        self.engine = engine
        self.formatter = make_formatter(config)
        self._translator = None  # translated dictation (dictation/translate.py)
        self.set_translation(config.dictation.translate_to)
        self.pipeline: DictationPipeline | None = None
        self.agent: AgentRunner | None = None
        self.speaker: Speaker | None = None  # answers read aloud
        self._confirm = confirm
        self._fillers: dict[int, threading.Timer] = {}  # request -> « Voyons voir… » to come
        self._request_ids = itertools.count(1)
        self._last_filler = ""
        self._on_agent_event = on_agent_event
        self._hotkey = None
        self._command_hotkey = None
        self._injector = None
        self._timings: TimingLog | None = None
        self._gpu_watch = GpuWatch()  # a laptop's card left in its low-power state
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._capture: bool | None = None  # current capture: True = command, False = dictation
        self._delayed_start: threading.Timer | None = None
        self._wake: WakeListener | None = None  # hands-free listening, while active
        self._standby_engine: SttEngine | None = None  # looks for the name (if not ``engine``)
        self._float16: bool | None = None  # a GPU computing float16 (the name's model)
        self._ticket: Ticket | None = None  # last hands-free request, while it can be taken back
        self._wake_trace = None  # the alerts and captures noted for the statistics (wake/trace.py)
        self._unnamed_requests: weakref.WeakSet = weakref.WeakSet()  # hands-free, without the name
        self._doubtful_requests: weakref.WeakSet = weakref.WeakSet()  # after a name barely alike
        self._dropped_requests: weakref.WeakSet = weakref.WeakSet()  # ... and absent from the text
        self._question: Question | None = None  # an action awaiting the user's confirmation
        self._feeder: StreamFeeder | None = None  # streaming dictation started from the keyboard
        self._dictation_stopped_at = -1e9  # a key press ended a streaming dictation (monotonic)
        self._dictation_window: str | None = None  # window in front at the last dictation's start
        self._windows = None  # WindowWatcher: the window in front known at once
        self._announcements: list[str] = []  # scheduled tasks' sentences waiting for silence
        self._announce_timer: threading.Timer | None = None
        # Settings changed by voice (agent/settings_tools.py): the interface saves them.
        self.on_settings_changed: Callable[[], None] | None = None
        self.on_open_help: Callable[[], None] | None = None  # the cheat sheet asked by voice
        self._control = None  # ControlServer: commands given as text (control.py)
        self._watchers: list[Callable[[dict], None]] = []  # their clients, following a request

    # --- lifecycle -----------------------------------------------------------------------

    def load(self) -> None:
        """Build and warm up every component. Raises on failure (missing permission, mic…)."""
        from orapheo.audio.capture import Recorder
        from orapheo.dictation import vad
        from orapheo.platform import create_hotkey, create_text_injector
        from orapheo.stt import create_engine

        config = self.config
        self._injector = create_text_injector(config)
        self._hotkey = create_hotkey(config)
        if config.hotkey.command_key:
            self._command_hotkey = create_hotkey(config, config.hotkey.command_key)
        if self.engine is None:
            engine = create_engine(config)
            engine.load()
            self.engine = engine
        vad.warm_up()
        recorder = Recorder(
            config.audio.input_device,
            max_duration_s=config.audio.max_capture_s,
            keep_open=config.audio.keep_open or config.wake.enabled,  # standby listens all along
            preroll_s=config.audio.preroll_s,
        )
        recorder.warm_up()
        self._timings = TimingLog(self.engine.label)
        self.pipeline = DictationPipeline(
            self.engine,
            self._injector,
            recorder,
            formatter=self.formatter,
            on_status=self._on_status,
            on_command=self._on_request,
            not_called=self._not_called,
        )
        if self._command_hotkey is not None or config.wake.enabled:
            from orapheo.agent.runner import AgentRunner
            from orapheo.desktop import indicator

            confirm = self._confirming if self._confirm is not None else None
            self.agent = AgentRunner(
                config,
                confirm=confirm,
                on_event=self._on_agent_event,
                controls=self,
                indicator=indicator.create(lambda: self.config.desktop.show_activity),
            )
            self.agent.start()  # the tool servers start in the background
            self.set_speech(config.tts.enabled)

    def start(self) -> None:
        if self.pipeline is None or self._hotkey is None:
            raise RuntimeError("load() must be called first")
        from orapheo.desktop import wayland

        self._windows = wayland.WindowWatcher()
        self._windows.start()  # gives up by itself on a desktop that does not publish its windows
        self.pipeline.start()
        self._hotkey.start(
            lambda: self._on_start(False),
            lambda: self._on_finish(False),
            lambda: self._on_cancel(False),
            self._on_double_tap,
            on_other_key=self.formatter.moved,  # the user typed: the text before the cursor changed
        )
        if self._command_hotkey is not None:
            self._command_hotkey.start(
                lambda: self._on_start(True), lambda: self._on_finish(True), lambda: self._on_cancel(True)
            )
        if self.config.wake.enabled and (problem := self.set_wake(True)):
            log.warning("Hands-free mode unavailable: %s", problem)
        if self.agent is not None:
            from orapheo.control import ControlServer

            control = ControlServer(self.control_request)
            try:
                control.start()
                self._control = control
            except OSError as exc:
                log.warning("Control channel unavailable: %s", exc)

    def stop(self, *, keep_engine: bool = False) -> None:
        """``keep_engine``: the dictation's model goes on with the next service; otherwise its
        memory is freed, before another one takes its place on the card."""
        if self._control is not None:
            self._control.stop()
            self._control = None
        for hotkey in (self._hotkey, self._command_hotkey):
            if hotkey is not None:
                hotkey.stop()
        self._hotkey = self._command_hotkey = None
        with self._lock:
            if self._delayed_start is not None:
                self._delayed_start.cancel()
                self._delayed_start = None
        self._cancel_fillers()
        with self._lock:
            timer, self._announce_timer = self._announce_timer, None
            self._announcements.clear()
        if timer is not None:
            timer.cancel()
        self._stop_feeder()
        self._stop_listener()
        if self.pipeline is not None:
            self.pipeline.stop()
        if self.agent is not None:
            self.agent.stop()
            self.agent = None
        if self._windows is not None:
            self._windows.stop()
            self._windows = None
        if self.speaker is not None:
            self.speaker.close()
            self.speaker = None
        close = getattr(self._injector, "close", None)
        if close is not None:
            close()
        self._injector = None
        self.set_translation("")
        engine, self._standby_engine = self._standby_engine, None
        if engine is not None:
            engine.close()
        if self.engine is not None and not keep_engine:
            self.engine.close()

    # --- controls ------------------------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def set_paused(self, paused: bool) -> None:
        """While paused, the hotkey is ignored and the microphone is closed."""
        if self._wake is not None:
            self._wake.reset()
        if paused:
            self._stop_feeder()
            if self.speaker is not None:
                self.speaker.stop()
            self._paused.set()
        else:
            self._paused.clear()
        recorder = self.pipeline.recorder if self.pipeline is not None else None
        if recorder is None:
            return
        if paused:
            recorder.close()
        else:
            try:
                recorder.open()
            except Exception as exc:  # opened again at the next key press, which reports it
                log.warning("Microphone not reopened: %s", exc)

    # --- hands-free mode ----------------------------------------------------------------

    @property
    def wake_active(self) -> bool:
        """Listening for the assistant's name."""
        return self._wake is not None

    def transcribe_sample(self, audio: np.ndarray) -> str:
        """What the dictation's transcription hears in ``audio`` (16 kHz), as Whisper writes it,
        without typing anything nor touching the dictation's state: the microphone test of the
        settings window. "" when there is no speech. Raises when the engine is not ready."""
        if self.pipeline is None or self.engine is None:
            raise RuntimeError(tr("transcription pas encore prête"))
        speech = self.pipeline.vad(audio)
        if speech.size / SAMPLE_RATE < 0.2:
            return ""
        return self.engine.transcribe(speech, prompt=self.formatter.prompt).strip()

    def set_wake(self, enabled: bool, *, close_mic: bool = False) -> str:
        """Listen for the name or not. ``close_mic``: the microphone closes outside the
        push-to-talk captures (« arrête d'écouter »). Returns why it is impossible ("" if done)."""
        recorder = self.pipeline.recorder if self.pipeline is not None else None
        if recorder is None:
            return ""
        if not enabled:
            self._stop_listener()
            if close_mic or not self.config.audio.keep_open:
                recorder.keep_open = False
                if not recorder.recording:
                    recorder.close()
            return ""
        if self.agent is None:
            return tr("Les commandes vocales ne sont pas disponibles.")
        if self._wake is None:
            self._wake = self._make_listener()
            self._wake.start()
            self._route_audio()
        recorder.keep_open = True
        if not self.paused:
            try:
                recorder.open()
            except Exception as exc:  # reported at the next key press
                log.warning("Microphone not opened: %s", exc)
        return ""

    def _stop_listener(self) -> None:
        wake, self._wake = self._wake, None
        if wake is not None:
            self._route_audio()
            wake.stop()

    def _route_audio(self) -> None:
        """The microphone's audio outside the captures: to the streaming dictation started from
        the keyboard, else to the hands-free listening, else nowhere."""
        if self.pipeline is None:
            return
        feeder, wake = self._feeder, self._wake
        self.pipeline.recorder.set_listener(
            feeder.push if feeder is not None else wake.push if wake is not None else None
        )

    def _make_listener(self) -> WakeListener:
        from orapheo.wake.listener import WakeListener, WakeOptions

        w = self.config.wake
        engine = self._name_engine()
        prompt = name_prompt(w.name, get_rules(self.config.language).command_style or None)

        def detect(audio):
            from orapheo.stt.local import FasterWhisperEngine

            if isinstance(engine, FasterWhisperEngine):  # greedy search: as good, cheaper (spike 4.1)
                return engine.transcribe(audio, prompt=prompt, beam_size=1)
            return engine.transcribe(audio, prompt=prompt)

        judge = self._make_judge(engine)
        voice, confirm = self._make_voice(engine)
        bare = self._make_bare(engine)
        listener: WakeListener

        def load() -> None:
            engine.load()
            try:
                judge.intonation.load()
            except Exception as exc:  # offline at the first use: the text alone decides
                log.warning("Smart Turn unavailable, the end of a request is judged on the text: %s", exc)
                judge.intonation = None
            if voice is not None:
                try:
                    voice.stream.encoder.load()
                    log.info("Name recognized in the user's voice (%d takes)", len(voice.model.templates))
                except Exception as exc:  # not downloadable: the transcribed standby
                    log.warning("Voice comparison unavailable, name looked for by transcription: %s", exc)
                    listener.drop_voice()

        options = WakeOptions(
            wait_after_name_s=w.wait_after_name_s,
            follow_up_s=w.follow_up_s,
            max_capture_s=min(self.config.audio.max_capture_s, w.max_request_s or float("inf")),
            recover_s=w.catch_back_s,
        )
        from orapheo.wake.trace import WakeTrace

        self._wake_trace = WakeTrace(
            info={
                "microphone": self.config.audio.input_device or "",
                "model": getattr(engine, "model_name", ""),
                "follow_up_s": w.follow_up_s,
            }
        )
        listener = WakeListener(
            w.name,
            detect,
            self._on_wake_event,
            busy=lambda: self.speaker is not None and self.speaker.busy,
            options=options,
            load=load,
            judge=judge,
            retract=self._retract_request,
            voice=voice,
            confirm=confirm,
            dictation=self._dictation_for,
            trace=self._wake_trace,
            bare=bare,
            bare_commands=self._bare_commands() if bare is not None else (),
            on_bare=self._on_bare_command if self.config.wake.bare_commands == "on" else None,
            bare_voice=self._make_bare_voice(voice) if bare is not None else None,
        )
        return listener

    def _bare_commands(self) -> tuple:
        from orapheo.wake.bare import user_commands

        return user_commands(get_rules(self.config.language).bare_commands, self.config.wake.bare_phrases)

    def _make_bare_voice(self, voice):
        """The commands without the name recognized by their sound too, with the encoder that
        looks for the name (``voice``); None without it (not loaded for this alone: 107 MB)."""
        if voice is None:
            return None
        from orapheo.wake.bare_voice import CommandVoice

        return CommandVoice(voice.stream.encoder)

    def _make_bare(self, engine: SttEngine):
        """The transcription of a short utterance said alone, looking for a command without the
        name (wake/bare.py), or None when they are off: Whisper on a window cut short, much
        quicker, then on its whole window when it wrote no command. No prompt: an example command
        would be written on noise (its echo)."""
        if self.config.wake.bare_commands not in ("observe", "on"):
            return None
        from orapheo.stt.local import FasterWhisperEngine
        from orapheo.wake.bare import SHORT_WINDOW_S, bare_command, without_repeats

        commands = self._bare_commands()

        def brief(audio, **options) -> str:
            scores: dict = {}
            text = engine.transcribe_brief(audio, details=scores, **options)
            bare.details = {"words": len(text.split()), **{k: round(v, 3) for k, v in scores.items()}}
            return text

        def bare(audio, wanted=lambda: True) -> str:
            bare.details = None
            if not isinstance(engine, FasterWhisperEngine):
                return engine.transcribe(audio)
            text = without_repeats(brief(audio, window_s=SHORT_WINDOW_S))
            if bare_command(text, commands) is not None or not wanted():
                return text
            return brief(audio)

        bare.details = None
        return bare

    # --- streaming dictation, hands-free ---------------------------------------------------

    def _dictation_for(self, heard: str):
        """« Jason, dictée » (listening thread): the streaming dictation it starts, else None."""
        from orapheo.wake.names import strip_name

        w, rules = self.config.wake, get_rules(self.config.language)
        if not is_phrase(strip_name(heard, w.name), rules.dictation_start, rules.politeness):
            return None
        if self._feeder is not None:  # one from the keyboard already (it has the microphone)
            return None
        stream = self._make_stream(lambda reason: self._on_stream_end(reason, wake=True), wake=True)
        if stream is None:
            return None
        self._cancel_fillers()
        message = tr("Dictée en cours. Pour finir : « {name}, c'est fini ».").format(name=w.name)
        self._on_status(Status(Stage.DICTATING, message=message, raw=heard, wake=True))
        return stream

    def _make_stream(
        self,
        on_end: Callable[[DictationEnd], None],
        *,
        wake: bool,
        collect: Callable[[Piece], None] | None = None,
    ) -> StreamingDictation | None:
        """A streaming dictation, typed like the key's dictation; None without Whisper on this
        computer (cost and quotas in the cloud): the dictation's own model when local, else the
        one looking for the name."""
        from orapheo.dictation.stream import StreamingDictation, StreamOptions

        w = self.config.wake
        engine = self.engine if hasattr(self.engine, "stream_words") else self._name_engine()
        if not hasattr(engine, "stream_words") or self._injector is None:
            return None
        self._check_window()
        trace = None
        if self.config.dictation.record_streams:
            from orapheo.dictation.trace import StreamTrace

            trace = StreamTrace.create(mode="wake" if wake else "key")
        return StreamingDictation(
            engine.stream_words,
            self.formatter,
            self._injector,
            get_rules(self.config.language),
            w.name,
            on_typed=lambda piece: (self._on_streamed(piece, wake), collect and collect(piece)),
            on_end=on_end,
            options=StreamOptions(idle_s=w.dictation_idle_s),
            trace=trace,
            help=lambda question: self.help_catalog().request(question, dictation=True),
            on_help=self._help_in_dictation,
        )

    def _on_streamed(self, piece, wake: bool = True) -> None:
        self._on_status(
            Status(
                Stage.DICTATING,
                text=piece.text,
                raw=piece.raw,
                deleted=piece.backspaces,
                message=piece.message,
                wake=wake,
            )
        )

    def _on_stream_end(self, reason: DictationEnd, *, wake: bool) -> None:
        from orapheo.dictation.stream import DictationEnd

        rules = get_rules(self.config.language)
        messages = {
            DictationEnd.FINISHED: tr("Dictée terminée."),
            DictationEnd.CANCELLED: tr("Dictée abandonnée : la phrase en cours n'a pas été tapée."),
            DictationEnd.IDLE: tr("Dictée terminée : plus personne ne parlait."),
            DictationEnd.KEY: tr("Dictée terminée (touche)."),
            DictationEnd.STOPPED: tr("Dictée terminée."),
        }
        self._on_status(Status(Stage.STANDBY, message=messages[reason], wake=wake))
        spoken = {DictationEnd.FINISHED: rules.dictation_finished, DictationEnd.CANCELLED: rules.cancelled}
        if self.speaker is not None and spoken.get(reason):
            self.speaker.say(spoken[reason])

        listener = self._wake
        if wake and listener is not None:
            listener.follow_up()

    # --- streaming dictation, from the keyboard ---------------------------------------------

    def _on_double_tap(self) -> None:
        """Two short taps on the dictation key: a streaming dictation, until the next tap."""
        self._on_cancel(False)  # (the second tap opened a capture, like any press)
        if time.monotonic() - self._dictation_stopped_at < RESTART_AFTER_STOP_S:
            return  # its first tap ended a dictation: that was all
        self._start_feeder()

    def _start_feeder(self) -> None:
        from orapheo.audio import tones
        from orapheo.dictation.stream import StreamFeeder

        self._cancel_fillers()  # (takes the lock)
        with self._lock:
            if self.paused or self.pipeline is None or self._capture is not None or self._feeder is not None:
                return
            if self._wake is not None and self._wake.dictating:
                return
            stream = self._make_stream(self._on_feeder_end, wake=False)
            if stream is None:
                self._on_status(
                    Status(Stage.ERROR, error=tr("La dictée en continu demande Whisper sur cet ordinateur."))
                )
                return
            busy = lambda: self.speaker is not None and self.speaker.busy  # noqa: E731
            feeder = StreamFeeder(stream, busy=busy)
            self._feeder = feeder
        recorder = self.pipeline.recorder
        feeder.start()
        self._route_audio()
        recorder.keep_open = True
        try:
            recorder.open()
        except Exception as exc:
            log.warning("Microphone not opened: %s", exc)
            feeder.stop()
            self._on_status(Status(Stage.ERROR, error=tr("Micro indisponible : {error}").format(error=exc)))
            return
        if self.config.wake.wake_tone:
            tones.play("wake", self.config.tts.output_device)
        log.info("Streaming dictation from the keyboard")
        message = tr("Dictée en cours. Pour finir : un appui sur {key}.").format(
            key=key_label(self.config.hotkey.dictation_key)
        )
        self._on_status(Status(Stage.DICTATING, message=message))

    def _on_feeder_end(self, reason: DictationEnd) -> None:
        """The keyboard's streaming dictation is over (its own thread): the microphone goes back
        to the hands-free listening, or closes."""
        self._release_feeder(reason)
        self._on_stream_end(reason, wake=False)

    def _release_feeder(self, reason: DictationEnd) -> None:
        from orapheo.audio import tones
        from orapheo.dictation.stream import DictationEnd

        with self._lock:
            self._feeder = None
        self._route_audio()
        recorder = self.pipeline.recorder if self.pipeline is not None else None
        if recorder is not None:
            keep = self.config.audio.keep_open or self._wake is not None
            recorder.keep_open = keep
            if not keep and not recorder.recording:
                recorder.close()
        if self.config.wake.wake_tone and reason is not DictationEnd.STOPPED:
            tones.play("end", self.config.tts.output_device)

    # --- dictation asked by the agent (« … que je vais te dicter ») -------------------------

    def dictate_for_agent(
        self, start_timeout_s: float = AGENT_DICTATION_START_S, before: str = ""
    ) -> tuple[str, str]:
        """A streaming dictation in the middle of a request (agent's thread, blocks until it
        ends): typed into the window in front as it is said, never through the model, with the
        usual dictation commands; ended by « <name>, c'est fini », the dictation key or a long
        silence. ``before``: said first (the summary of the mail the user replies to). Returns
        (the text typed, how it ended: finished, cancelled, idle, key, stopped, silent —
        nothing said in time —, busy, unavailable)."""
        from orapheo.dictation.stream import DictationEnd, StreamFeeder

        rules = get_rules(self.config.language)
        name = self.config.wake.name.capitalize()
        self._cancel_fillers()
        if self.speaker is not None:  # said before listening: it must not be typed
            intro = rules.agent_dictation_intro.format(name=name)
            self.speaker.say(f"{before} {intro}" if before else intro)
            deadline = time.monotonic() + 20 + len(before) / 10  # ~15 characters a second
            time.sleep(0.3)
            while self.speaker.busy and time.monotonic() < deadline:
                time.sleep(0.1)
        typed: list[str] = [""]
        ended = threading.Event()
        outcome: dict[str, str] = {}

        def collect(piece: Piece) -> None:
            text = typed[0]
            if piece.backspaces:
                text = text[: max(0, len(text) - piece.backspaces)]
            typed[0] = text + (piece.typed if piece.typed is not None else piece.text)

        def on_end(reason: DictationEnd) -> None:
            outcome.setdefault("reason", reason.value)
            self._release_feeder(reason)
            ended.set()

        with self._lock:
            if self.paused or self.pipeline is None or self._capture is not None or self._feeder is not None:
                return "", "busy"
            if self._wake is not None and self._wake.dictating:
                return "", "busy"
            stream = self._make_stream(on_end, wake=False, collect=collect)
            if stream is None:
                return "", "unavailable"
            busy = lambda: self.speaker is not None and self.speaker.busy  # noqa: E731
            feeder = StreamFeeder(stream, busy=busy)
            self._feeder = feeder
        recorder = self.pipeline.recorder
        feeder.start()
        self._route_audio()
        recorder.keep_open = True
        try:
            recorder.open()
        except Exception as exc:
            log.warning("Microphone not opened: %s", exc)
            feeder.stop()
            return "", "unavailable"
        log.info("Streaming dictation asked by the agent")
        message = tr("Dictée pour la commande en cours. Pour finir : « {name}, c'est fini ».").format(
            name=name
        )
        self._on_status(Status(Stage.DICTATING, message=message))
        if not ended.wait(start_timeout_s) and not typed[0].strip():
            outcome["reason"] = "silent"  # nothing said: the request goes on without it
            feeder.stop(DictationEnd.IDLE)
            feeder.join(timeout=5)
        ended.wait()
        feeder.join(timeout=5)
        self._on_status(Status(Stage.PROCESSING, message=tr("Dictée terminée : la commande continue.")))
        return typed[0].strip(), outcome.get("reason", "stopped")

    def _stop_feeder(self) -> None:
        feeder = self._feeder
        if feeder is not None:
            feeder.stop()
            feeder.join(timeout=5)

    def _keys_first(self) -> None:
        """A key was pressed: hands-free captures are abandoned, and a streaming dictation ends
        (the sentence in progress typed)."""
        from orapheo.dictation.stream import DictationEnd

        feeder, wake = self._feeder, self._wake
        if feeder is not None or (wake is not None and wake.dictating):
            self._dictation_stopped_at = time.monotonic()
        if feeder is not None:
            feeder.stop(DictationEnd.KEY)
        if wake is not None:
            wake.reset()

    def _make_voice(self, engine: SttEngine):
        """The name compared with the user's recording of it, when there is one (wake/voice.py),
        and its confirmation by Whisper: the name must start a sentence."""
        w = self.config.wake
        if not w.voice:
            return None, None
        from orapheo.stt.local import FasterWhisperEngine
        from orapheo.wake.voice import Encoder, VoiceMatcher, VoiceModel, other_recorded_names

        model = VoiceModel.for_name(w.name)
        if model is None and (others := other_recorded_names(w.name)):
            log.warning(
                "Voice recorded for %s, not for « %s »: wake by transcription (slower)",
                ", ".join(f"« {n} »" for n in others),
                w.name,
            )
        if model is None or not isinstance(engine, FasterWhisperEngine):
            return None, None
        from orapheo.wake.names import echoes_prompt, name_index, name_starts_sentence

        rules = get_rules(self.config.language)
        prompt = rules.name_confirm_prompt.format(name=w.name)
        checks = [p.format(name=w.name) for p in rules.name_check_prompts]

        def recheck(audio, at: float) -> str | None:
            """The text after the name looked like the prompt's command: transcribed again
            with other example commands, it must still start a sentence and not be theirs."""
            rest = None
            for other in checks:
                rest = name_starts_sentence(engine.transcribe_words(audio, prompt=other), w.name, at)
                if rest is None or echoes_prompt(rest, other, w.name):
                    return None
            return rest

        def confirm(audio, at: float) -> str | None:
            confirm.details = None
            scores: dict = {}
            words = engine.transcribe_words(audio, prompt=prompt, details=scores)
            heard = "".join(word for word, _, _ in words).strip()
            # Only shown with ``orapheo -v``, in the terminal (and in the wake trace with
            # ``--wake-trace``): nothing is kept otherwise.
            log.info("Name alert, heard: « %s »", heard)
            index = name_index(words, w.name, at)
            probabilities = scores.get("probabilities") or []
            confirm.details = {  # for the wake trace (wake/listener.py)
                "heard": heard,
                "words": len(words),
                "name_prob": round(probabilities[index], 3)
                if index is not None and index < len(probabilities)
                else None,
                "avg_logprob": None if scores.get("avg_logprob") is None else round(scores["avg_logprob"], 3),
                "no_speech_prob": None
                if scores.get("no_speech_prob") is None
                else round(scores["no_speech_prob"], 3),
            }
            rest = name_starts_sentence(words, w.name, at)
            if rest is not None and checks and echoes_prompt(rest, prompt, w.name):
                rest = recheck(audio, at)
                confirm.details["echo"] = "kept" if rest is not None else "refused"
                log.info("Name alert like the prompt's command: %s", confirm.details["echo"])
            return rest

        confirm.details = None
        return VoiceMatcher(model, Encoder()), confirm

    def _make_judge(self, engine: SttEngine):
        """Is a paused request finished? Its intonation (Smart Turn) and its text, transcribed
        on this computer with the name alone as prompt (spike 4.2: a whole example command
        makes Whisper invent the end of the sentence)."""
        from orapheo.wake.turn import SmartTurn, TurnJudge, TurnOptions

        w = self.config.wake
        prompt = f"{w.name},"
        options = TurnOptions(
            finished_s=w.end_finished_s, doubt_s=w.end_doubt_s, unfinished_s=w.end_unfinished_s
        )
        return TurnJudge(
            lambda audio: engine.transcribe(audio, prompt=prompt),
            get_rules(self.config.language),
            intonation=SmartTurn(),
            options=options,
            name=w.name,
        )

    def _retract_request(self) -> bool:
        """The user speaks again right after a hands-free request: take it back if it has
        had no effect yet (listening thread)."""
        with self._lock:
            ticket, self._ticket = self._ticket, None
        return ticket is not None and ticket.retract()

    def _name_engine(self) -> SttEngine:
        """The model looking for the name, always on this computer: the dictation's own when it
        is local and on a GPU computing float16, else a small local one (cloud dictation, an
        older GPU or the processor: the name's confirmation, the end of a request and a spoken
        « oui » each wait for it; large-v3-turbo takes 1.3 s on a GTX 1050 Ti, small 0.4 s)."""
        stt, model = self.config.stt, self.config.wake.model
        local = stt.engine == "local" and self.engine is not None
        if local and (model == stt.model or (model == "" and self._dictation_model_quick())):
            return self.engine
        if self._standby_engine is None:
            from orapheo.stt.local import FasterWhisperEngine

            device = stt.device if stt.engine == "local" else "auto"
            self._standby_engine = FasterWhisperEngine(
                model or "small", language=self.config.language, device=device
            )
        return self._standby_engine

    def _dictation_model_quick(self) -> bool:
        """The local dictation's model answers at once: on a GPU computing float16, or a
        model no bigger than the one taken otherwise."""
        if self.config.stt.model in SMALL_MODELS:
            return True
        if self._float16 is None:
            from orapheo.stt.local import computes_float16

            self._float16 = self.config.stt.device != "cpu" and computes_float16()
        return self._float16

    def _on_bare_command(self, command) -> None:
        """« Plus bas » said alone (wake/bare.py): its keys pressed in the window in front, on
        the listening thread (a key press is immediate)."""
        from orapheo.desktop import keys

        try:
            keys.press(command.keys)
        except Exception as exc:  # (no virtual keyboard nor wtype)
            log.warning("Command without the name « %s » not done: %s", command.keys, exc)

    def _on_wake_event(self, event: WakeEvent, audio) -> None:
        """Called on the listening thread."""
        from orapheo.audio import tones
        from orapheo.wake.listener import WakeEvent
        from orapheo.wake.voice import DOUBTFUL_SCORE

        sounds = self.config.wake.tones
        device = self.config.tts.output_device
        if event is WakeEvent.WAKE:
            self._cancel_fillers()  # the user speaks: no waiting sentence over them
            self._wake_output()
            wake = self._wake
            if sounds or (self.config.wake.wake_tone and wake is not None and wake.named):
                tones.play("wake", device)
            self._on_status(Status(Stage.LISTENING, command=True, wake=True))
        elif event is WakeEvent.RESUMED:  # the request was taken back: it goes on
            self._cancel_fillers()
            self._on_status(Status(Stage.LISTENING, command=True, wake=True))
        elif event is WakeEvent.REQUEST:
            from orapheo.agent.ticket import Ticket

            if sounds:
                tones.play("end", device)
            ticket = Ticket()
            with self._lock:
                self._ticket = ticket
            wake = self._wake
            if wake is not None and wake.last_start in ("follow_up", "catch_back"):
                self._unnamed_requests.add(ticket)
            elif wake is not None and wake.last_score is not None and wake.last_score >= DOUBTFUL_SCORE:
                self._doubtful_requests.add(ticket)
            if self._wake_trace is not None and wake is not None:
                self._wake_trace.link(ticket, wake.last_capture)
            if self.pipeline is not None:
                self.pipeline.submit_command(audio, self.config.wake.name, ticket)
        elif event is WakeEvent.CANCEL:
            self._on_status(Status(Stage.CANCELLED, command=True, wake=True))
            wake = self._wake
            sentence = get_rules(self.config.language).request_too_long
            named = wake is not None and wake.last_start in ("name", "transcribed")
            if named and wake.last_end == "too_long":
                log.info("Hands-free request too long: dropped")
                if self.speaker is not None and sentence:
                    self.speaker.say(sentence)
        elif event is WakeEvent.FOLLOW_UP:
            self._on_status(Status(Stage.FOLLOW_UP, command=True, wake=True))
        elif event is WakeEvent.STANDBY:
            self._on_status(Status(Stage.STANDBY, command=True, wake=True))
        elif event is WakeEvent.DICTATION:  # announced by _dictation_for
            pass

    def _not_called(self, raw: str, ticket) -> bool:
        """The name was recognized with a doubtful score and the request's text (``raw``) does not
        hold it: a conversation or the television, not a call. Nothing is sent nor said, and no
        follow-up window opens: the model's answer to it used to catch the rest of the
        conversation. False if the request was taken back meanwhile (its capture goes on)."""
        from orapheo.wake.names import has_name

        if ticket not in self._doubtful_requests or has_name(raw, self.config.wake.name):
            return False
        if not ticket.commit():
            return False
        self._dropped_requests.add(ticket)
        if self._wake is not None:
            self._wake.dismiss()
        return True

    def _cancel_request(self, request: str, ticket=None) -> bool:
        """« Laisse tomber », « annule »… (alone, or ending the request): stop the requests under
        way and the reading, answer « D'accord. ». True if ``request`` was one. « Oublie » with
        nothing under way keeps its meaning: forget the conversation (the agent does it)."""
        from orapheo.agent.conversation import is_forget_request
        from orapheo.wake.names import is_cancel

        rules = get_rules(self.config.language)
        if not is_cancel(request, rules):
            return False
        speaker = self.speaker
        reading = speaker is not None and speaker.busy
        if is_forget_request(request) and not self.agent.pending and not reading:
            return False
        if ticket is not None and not ticket.commit():
            self._withdrawn(request)
            return True
        self._cancel_fillers()
        cancelled = self.agent.cancel()
        if speaker is not None:
            speaker.stop()
        log.info(
            "« %s »: %d request(s) cancelled%s", request, cancelled, ", reading stopped" if reading else ""
        )
        if cancelled > 1:
            message = tr("{count} demandes annulées.").format(count=cancelled)
        elif cancelled or not is_phrase(request, rules.cancel_phrases, rules.politeness):
            message = tr("Demande annulée.")  # one under way, or this one (« ouvre…, non, laisse tomber »)
        else:
            message = tr("Lecture interrompue.") if reading else tr("Rien n'était en cours.")
        self._answer_here(request, rules.cancelled, message)
        return True

    def _listening_request(self, request: str, ticket=None) -> bool:
        """« Arrête d'écouter » / « reprends l'écoute »: handled here, not by the agent. True if
        ``request`` was one of them; it is answered like any request (the interface waits for
        an answer to every request it was told about). Taken back meanwhile: nothing done."""
        rules = get_rules(self.config.language)
        stop = is_phrase(request, rules.stop_listening, rules.politeness)
        if not stop and not is_phrase(request, rules.resume_listening, rules.politeness):
            return False
        if ticket is not None and not ticket.commit():
            self._withdrawn(request)
            return True
        if stop:
            self.set_wake(False, close_mic=True)
            message = tr(
                "Micro fermé : je n'écoute plus mon prénom. Pour reprendre : menu de l'icône, "
                "ou la touche des commandes et « reprends l'écoute »."
            )
            self._answer_here(request, rules.stopped_listening, message)
            self._on_status(Status(Stage.SLEEP, command=True))
            return True
        problem = self.set_wake(True)  # « reprends l'écoute »
        name = self.config.wake.name
        if problem:
            self._answer_here(request, "", problem, error=problem)
        else:
            message = tr("J'écoute de nouveau : dites « {name} » suivi de votre demande.").format(name=name)
            self._answer_here(
                request,
                tr("Je vous écoute. Dites {name} quand vous avez besoin de moi.").format(name=name),
                message,
            )
        self._on_status(Status(Stage.STANDBY, command=True, wake=True))
        return True

    # --- help (help.py) ----------------------------------------------------------------

    def help_catalog(self):
        """The cheat sheet for this configuration: what the assistant can do is what the
        first model is offered (all of it before the tools are known)."""
        from orapheo.help import catalog_for

        runner = self.agent
        agent = getattr(runner, "agent", None)
        available = None
        if agent is not None:
            models = self.config.llm.models
            model = models[0] if models else ""

            def available(names) -> bool:
                tools = [t for t in (agent.hub.get(n) for n in names) if t is not None]
                return any(agent.policy.level(model, t.name, t.server, t.risky) != "deny" for t in tools)

        return catalog_for(self.config, available, macros=agent is None or agent.macros is not None)

    def _help_request(self, request: str, ticket=None) -> bool:
        """« Aide », « comment je fais pour effacer un mot ? »: answered here, not by the
        model. True if ``request`` was one; a question about anything else goes to the model."""
        asked = self.help_catalog().request(request)
        if asked is None:
            return False
        if ticket is not None and not ticket.commit():
            self._withdrawn(request)
            return True
        if asked.general:
            log.info("« %s »: cheat sheet", request)
            if self.on_open_help is not None:
                self.on_open_help()
            self._answer_here(
                request, get_rules(self.config.language).help_opened, tr("Aide-mémoire ouvert.")
            )
        else:
            item = asked.item
            log.info("« %s »: help, « %s »", request, item.phrase)
            self._answer_here(request, item.answer, f"{item.phrase} : {item.explain}")
        return True

    def _help_in_dictation(self, asked) -> None:
        """Help asked during a hands-free dictation: said, and shown (no window: it would take
        the keyboard from the dictation)."""
        catalog = self.help_catalog()
        if asked.general:
            spoken = message = catalog.dictation_summary()
        else:
            spoken, message = asked.item.answer, f"{asked.item.phrase} : {asked.item.explain}"
        self._on_status(
            Status(Stage.NOTICE, text=spoken, message=message, raw=tr("Aide-mémoire"), command=True)
        )
        if self.speaker is not None:
            self.speaker.say(spoken)

    def _answer_here(self, request: str, spoken: str, message: str, *, error: str = "") -> None:
        """Answer a request without the agent: notification, and ``spoken`` read aloud."""
        self._on_status(
            Status(
                Stage.ANSWER, text=spoken or message, message=message, error=error, raw=request, command=True
            )
        )
        if self.speaker is not None and spoken:
            self.speaker.say(spoken)

    def set_speech(self, enabled: bool) -> str:
        """Read the answers aloud or not. Returns why it is impossible ("" when done)."""
        if not enabled or self.agent is None:
            if self.speaker is not None:
                self.speaker.close()
                self.speaker = None
            return ""
        if self.speaker is None:
            from orapheo.tts import create_speaker, unavailable

            if problem := unavailable(self.config):
                return problem
            self.speaker = create_speaker(self.config)
            self.speaker.start()  # the voice loads in the background
        return ""

    def set_voice(self, voice: str) -> str:
        """Another voice for the answers (``config.tts.voice`` already set): loaded again."""
        if self.speaker is None:
            return ""
        self.set_speech(False)
        return self.set_speech(True)

    # --- scheduled tasks (agent/tasks.py) -----------------------------------------------

    def servers_awaiting(self, awaiting: dict[str, str]) -> None:
        """Tool servers the user added, not started until they approve them (agent/trust.py;
        agent's thread, at its start): notified, not spoken."""
        from orapheo.agent.trust import WHERE

        names = ", ".join(f"« {name} » ({tr(why)})" for name, why in awaiting.items())
        plural = len(awaiting) > 1
        self._on_status(
            Status(
                Stage.NOTICE,
                message=(
                    tr("Ces serveurs d’outils attendent votre accord avant d'être lancés : {names}. {where}.")
                    if plural
                    else tr("Ce serveur d’outils attend votre accord avant d'être lancé : {names}. {where}.")
                ).format(names=names, where=tr(WHERE)),
                raw=tr("Serveurs d'outils en attente"),
                command=True,
            )
        )

    def announce_task(self, title: str, message: str, spoken: str) -> None:
        """A scheduled task speaks (agent's thread): notified at once; read aloud once the user
        is neither dictating nor waiting for an answer."""
        self._on_status(Status(Stage.NOTICE, text=spoken, message=message, raw=title, command=True))
        if not spoken or self.speaker is None:
            return
        with self._lock:
            self._announcements.append(spoken)
        self._say_announcements()

    def _busy_speaking(self) -> bool:
        """The voice would cut the user or another answer off."""
        wake = self._wake
        agent = self.agent
        return (
            self._capture is not None
            or self._feeder is not None
            or self._question is not None
            or (wake is not None and wake.dictating)
            or (agent is not None and agent.busy)
        )

    def busy(self) -> bool:
        """The user is speaking, waits for an answer, is asked something or hears the voice: no
        restart now (update)."""
        speaker = self.speaker
        return self._busy_speaking() or (speaker is not None and speaker.busy)

    def _say_announcements(self) -> None:
        with self._lock:
            self._announce_timer = None
            if not self._announcements:
                return
            if self._busy_speaking():
                self._announce_timer = threading.Timer(ANNOUNCE_RETRY_S, self._say_announcements)
                self._announce_timer.daemon = True
                self._announce_timer.start()
                return
            sentences, self._announcements = self._announcements, []
        speaker = self.speaker
        if speaker is not None:
            speaker.wake_output()
            for sentence in sentences:
                speaker.say(sentence)

    def control_request(self, request: str, emit: Callable[[dict], None]) -> None:
        """A command given as text through the local channel (control.py; its thread): handled as
        if said with the command key — confirmation, answer read aloud, journal —, its progress
        and its answer sent to ``emit``. Returns once it is over."""
        if self.agent is None:
            emit({"event": "answer", "error": tr("les commandes vocales ne sont pas actives")})
            return
        done = threading.Event()
        request_id = next(self._request_ids)

        def answered(result: AgentResult) -> None:
            try:
                self._on_answer(result, request_id)
            finally:
                emit({
                    "event": "answer", "answer": result.answer, "error": result.error,
                    "turns": result.turns, "duration_s": round(result.duration_s, 1),
                    "models": list(dict.fromkeys(result.models)), "plan": result.plan,
                    "actions": [
                        {"tool": a.tool, "arguments": a.arguments, "ok": a.ok, "decision": a.decision,
                         "result": a.result[:2000]}
                        for a in result.actions
                    ],
                })  # fmt: skip
                done.set()

        self._watchers.append(emit)
        try:
            self._wake_output()
            self._on_status(Status(Stage.REQUEST, text=request, raw=request, command=True))
            self.agent.submit(request, answered, voice={"control": True}, desktop=self._desktop_context())
            done.wait()
        finally:
            self._watchers.remove(emit)

    def submit_task_request(self, request: str) -> None:
        """A scheduled request, replayed through the model like a spoken one."""
        if self.agent is not None:
            self.agent.submit(request, self._on_answer, voice={"scheduled": True})

    @property
    def scheduler(self):
        """The scheduled tasks, once the agent is open (None before, or without commands)."""
        agent = getattr(self.agent, "agent", None)
        return getattr(agent, "scheduler", None)

    @property
    def works(self):
        """The work handed over to Claude Code (agent/delegate.py); None without it."""
        agent = getattr(self.agent, "agent", None)
        return getattr(agent, "works", None)

    def settings_changed(self) -> None:
        if self.on_settings_changed is not None:
            self.on_settings_changed()

    @property
    def punctuation(self) -> Punctuation:
        return self.formatter.punctuation

    def set_punctuation(self, mode: Punctuation) -> None:
        self.formatter.punctuation = mode

    @property
    def translation(self) -> str:
        """The language dictation is translated into; empty: typed as said."""
        return self.formatter.translate_to

    def set_translation(self, target: str) -> None:
        """Translate dictation into ``target`` from now on (empty, or the language spoken: not)."""
        from orapheo.dictation.translate import Translator

        target = target if target != self.config.language else ""
        old = self._translator
        if target and old is not None and old.target == target:
            return
        self._translator = Translator(self.config, target) if target else None
        self.formatter.translate = self._translator
        self.formatter.translate_to = target
        if old is not None:
            old.close()

    def _on_status(self, status: Status) -> None:
        if self._timings is not None:
            self._timings.record(status)
        self.on_status(status)
        self._check_gpu(status)
        for watch in list(self._watchers):
            watch(
                {
                    "event": "status",
                    "stage": status.stage.value,
                    "message": status.message,
                    "text": status.text,
                }
            )
        if status.wake and status.ticket is not None and self._wake_trace is not None:
            self._trace_result(status)
        if status.stage is Stage.NO_SPEECH and status.wake:
            if status.ticket is not None and status.ticket in self._dropped_requests:
                log.info("Name not in the request's text: not for the assistant, back to standby")
            elif status.ticket is not None and status.ticket in self._unnamed_requests:
                # Started without the name (follow-up window): most often a noise, transcribed
                # as nothing or as the vocabulary alone. Back to standby, silently: saying it
                # and listening again chained false requests (test day of 20 December 2026).
                log.info("Nothing understood in a follow-up: back to standby")
            else:
                self._not_understood()

    def _check_gpu(self, status: Status) -> None:
        """Say when transcription is slow because the graphics card is held back."""
        if status.stage not in (Stage.TYPED, Stage.REQUEST) or not getattr(self.engine, "on_gpu", False):
            return
        if not self._gpu_watch.transcribed(status.stt_s):
            return
        log.warning("The GPU stays in its low-power state although plugged in")
        if has_powerd():
            advice = tr(
                "Dans un terminal : sudo systemctl restart nvidia-powerd. Si cela ne suffit pas, "
                "redémarrez l'ordinateur."
            )
        else:
            advice = tr("Redémarrez l'ordinateur pour la débloquer.")
        message = tr("La carte graphique est restée en mode économie d'énergie.") + " " + advice
        self.on_status(Status(Stage.NOTICE, raw=tr("Transcription ralentie"), message=message, lasting=True))

    def _trace_result(self, status: Status) -> None:
        """What the transcription made of a hands-free request, for the wake trace."""
        from orapheo.wake.names import from_name, starts_with_name, strip_name, tokens

        if status.stage not in (Stage.REQUEST, Stage.NO_SPEECH, Stage.ERROR):
            return
        name = self.config.wake.name
        raw = status.raw.strip()
        rest = tokens(strip_name(from_name(raw, name), name))
        vocabulary = [tokens(v) for v in self.config.dictation.vocabulary]
        self._wake_trace.result(
            status.ticket,
            "not_called" if status.ticket in self._dropped_requests else status.stage.value,
            raw=raw,
            audio_s=round(status.audio_s, 2),
            speech_s=round(status.speech_s, 2),
            words=len(status.text.split()),
            name_in_text=starts_with_name(from_name(raw, name), name),
            vocabulary_only=bool(rest) and rest in vocabulary,
        )

    def _not_understood(self) -> None:
        """The name was heard, then nothing understood: say so (the wake sound promised an
        answer), and let the user repeat without the name."""
        sentence = get_rules(self.config.language).not_understood
        if self.speaker is not None and sentence:
            self.speaker.say(sentence)
        wake = self._wake
        if wake is not None:
            wake.follow_up()

    # --- hotkeys (one capture at a time; the other key is ignored meanwhile) --------------

    def _on_start(self, command: bool) -> None:
        self._cancel_fillers()  # the user speaks: no waiting sentence over them
        with self._lock:
            if self.paused or self.pipeline is None or self._capture is not None:
                return
            # The key comes first: hands-free capture abandoned, streaming dictation ended. The
            # command key (Right Shift) also types capitals: a dictation ends once it is held.
            delayed = command and COMMAND_START_DELAY_S > 0
            if not delayed:
                self._keys_first()
            elif self._wake is not None and not self._wake.dictating:
                self._wake.reset()
            self._capture = command
            if not command:
                self._check_window()
            # The user speaks over the answer: stop reading it, and keep it out of the capture.
            if self.speaker is not None and self.speaker.stop():
                self.pipeline.recorder.drop_preroll()
            if command:  # an answer will be read: wake the audio output up (after stop())
                self._wake_output()
            if command and COMMAND_START_DELAY_S > 0:
                self._delayed_start = threading.Timer(COMMAND_START_DELAY_S, self._start_delayed)
                self._delayed_start.daemon = True
                self._delayed_start.start()
                return
        self.pipeline.on_start(command)

    def _front_window(self):
        """The window in front (desktop/wayland.py), else None; raises WindowsUnavailable
        without a compositor publishing its windows."""
        from orapheo.desktop import wayland

        return wayland.front_window(self._windows)

    def open_windows(self):
        """The open windows as followed, at once (agent/tidy.py); None while unknown: asked then."""
        watcher = self._windows
        return watcher.windows() if watcher is not None and watcher.ready else None

    def _check_window(self) -> None:
        """A dictation starts: if another window is in front than at the previous one, the
        formatter forgets the text typed (no capital at a new message's start, or a space left
        before a « point »). Known at once when the windows are followed, else asked in the
        background (0.2 to 0.3 s): ready by the first words typed."""

        def check() -> None:
            try:
                window = self._front_window()
            except Exception as exc:  # another desktop than COSMIC, no compositor
                log.debug("Window in front unknown: %s", exc)
                return
            if window is None:
                return
            previous, self._dictation_window = self._dictation_window, window.id
            if previous is not None and window.id != previous:
                self.formatter.moved()

        if self._windows is not None and self._windows.ready:
            check()
        else:
            threading.Thread(target=check, name="window-check", daemon=True).start()

    def _desktop_context(self) -> str:
        """The window in front as the request is handed over, for the model (desktop/context.py);
        empty when turned off or unknown."""
        if not self.config.desktop.window_context:
            return ""
        from orapheo.desktop.context import describe_front

        try:
            window = self._front_window()
        except Exception as exc:  # another desktop than COSMIC, no compositor
            log.debug("Window in front unknown: %s", exc)
            return ""
        return describe_front(window, self.config.desktop.never_read)

    def _start_delayed(self) -> None:
        # Under the lock: a release at the same moment must see the microphone open.
        with self._lock:
            if self._delayed_start is None:  # released or cancelled meanwhile
                return
            self._delayed_start = None
            self._keys_first()
            if self.pipeline is not None:
                self.pipeline.on_start(True)

    def _end_capture(self, command: bool) -> bool:
        """Release the capture owned by this key; False if it owned none, or never opened the mic."""
        with self._lock:
            if self._capture is not command:
                return False
            self._capture = None
            if self._delayed_start is not None:  # the microphone never opened
                self._delayed_start.cancel()
                self._delayed_start = None
                return False
        return self.pipeline is not None and self.pipeline.recorder.recording

    # A capture started before a pause still ends normally; without a capture, nothing happens.
    def _on_finish(self, command: bool) -> None:
        if self._end_capture(command):
            self.pipeline.on_finish()

    def _on_cancel(self, command: bool) -> None:
        if self._end_capture(command):
            self.pipeline.on_cancel()

    # --- voice commands --------------------------------------------------------------------

    def _on_request(self, status: Status) -> None:
        if self.agent is None:
            return
        try:
            self._hand_over(status)
        except Exception as exc:  # never leave the interface waiting for an answer
            log.exception("Voice command not handed over")
            self._answer_here(
                status.text,
                "",
                tr("La commande n'a pas pu être traitée : {error}").format(error=exc),
                error=str(exc),
            )

    def _hand_over(self, status: Status) -> None:
        ticket = status.ticket
        self._wake_output()  # an answer will be read: the audio output must be awake by then
        with self._lock:
            question = self._question
        if question is not None and not question.future.done():  # the command key: an answer
            if ticket is not None:
                ticket.commit()
            message = tr("réponse à la question")
            self._on_status(
                Status(Stage.RETRACTED, text=status.text, raw=status.text, message=message, command=True)
            )
            self._heard(question, f"« {status.text} » ({tr('touche de commande')})")
            self._answer(question, status.text)
            return
        if (
            self._cancel_request(status.text, ticket)
            or self._listening_request(status.text, ticket)
            or self._help_request(status.text, ticket)
        ):
            return
        voice = {  # for the journal: what Whisper heard, and the time it took
            "heard": status.raw.strip(),
            "audio_s": round(status.audio_s, 2),
            "speech_s": round(status.speech_s, 2),
            "stt_s": round(status.stt_s, 2),
        }
        if status.wake:
            voice["hands_free"] = True
        request_id = next(self._request_ids)
        delay = self.config.tts.filler_delay_s
        if self.speaker is not None and delay > 0:
            timer = threading.Timer(delay, self._say_filler, args=(request_id,))
            timer.daemon = True
            with self._lock:
                self._fillers[request_id] = timer
            timer.start()
        wake = status.wake
        if ticket is not None:
            ticket.on_retract(lambda: self._withdrawn(status.text, request_id))
        self.agent.submit(
            status.text,
            lambda result: self._on_answer(result, request_id, wake),
            voice=voice,
            ticket=ticket,
            desktop=self._desktop_context(),
        )

    def _withdrawn(self, request: str, request_id: int = 0) -> None:
        """A request taken back (the user went on speaking) or cancelled without any effect: no
        waiting sentence, and the interface stops waiting for its answer."""
        with self._lock:
            timer = self._fillers.pop(request_id, None)
        if timer is not None:
            timer.cancel()
        self._on_status(Status(Stage.RETRACTED, text=request, raw=request, command=True, wake=True))

    def _wake_output(self) -> None:
        """A request is coming: wake the audio output up now (it sleeps when unused and lost
        the first words of an answer)."""
        speaker = self.speaker
        if speaker is not None:
            speaker.wake_output()

    def _say_filler(self, request_id: int) -> None:
        """The answer is late: a few words, so that the user knows it is coming."""
        from orapheo.tts import filler

        with self._lock:
            if self._fillers.pop(request_id, None) is None or self._capture is not None:
                return
            speaker = self.speaker
        if speaker is None or self.paused:
            return
        sentence = filler(self.config.language, self._last_filler)
        if speaker.say(sentence, filler=True):
            self._last_filler = sentence

    def _cancel_fillers(self) -> None:
        with self._lock:
            timers, self._fillers = list(self._fillers.values()), {}
        for timer in timers:
            timer.cancel()

    def _confirming(self, request: str, action, tool):
        """A question for the user (agent's thread): the window, and the question read aloud;
        the first answer wins, a click or the voice (the waiting sentence would talk over it)."""
        from orapheo.agent.journal import action_request

        self._cancel_fillers()
        future = self._confirm(request, action, tool)
        label = action_request(action)
        rules = get_rules(self.config.language)
        question = Question(future, confirm_sentence(rules, action, label), action=action)
        for watch in list(self._watchers):
            watch({"event": "question", "text": question.text})
        with self._lock:
            self._question = question
        future.add_done_callback(lambda _future: self._question_closed(question))
        if not future.done():
            self._ask(question, question.text)
        return future

    def _ask(self, question: Question, sentence: str) -> None:
        """Say ``sentence``, then listen for the answer (hands-free: no name needed; also the
        command key, any time)."""
        if self.speaker is not None:
            self.speaker.say(sentence)  # before listening: its own voice is never the answer
        wake = self._wake
        if wake is not None:
            wake.expect_answer(lambda audio: self._on_voice_answer(question, audio), ANSWER_TIMEOUT_S)

    def _on_voice_answer(self, question: Question, audio) -> None:
        """Hands-free answer heard (listening thread); None: nothing said in time."""
        if question.future.done():
            return
        rules = get_rules(self.config.language)
        if audio is None:  # the window stays open for a click
            self._heard(question, tr("rien entendu"))
            if self.speaker is not None:
                self.speaker.say(rules.confirm_nothing_heard)
            return
        self._on_status(Status(Stage.STANDBY, command=True, wake=True))  # the agent goes on
        engine = self._name_engine()
        try:
            if hasattr(engine, "transcribe_scored"):
                text, confidence = engine.transcribe_scored(audio, prompt=rules.answer_prompt)
            else:
                text, confidence = engine.transcribe(audio, prompt=rules.answer_prompt), 0.0
        except Exception:
            log.exception("Spoken answer not transcribed")
            text, confidence = "", float("-inf")
        log.info("Answer heard: « %s » (confidence %.2f)", text, confidence)
        self._heard(question, f"« {text} » ({confidence:.2f})")
        self._answer(question, text, sure=confidence >= YES_MIN_CONFIDENCE)

    @staticmethod
    def _heard(question: Question, what: str) -> None:
        """A spoken answer noted in the action asked about: the journal tells what was heard
        when a « oui » was taken for a no (18 December 2026)."""
        heard = getattr(question.action, "heard", None)
        if isinstance(heard, list):
            heard.append(what)

    def _answer(self, question: Question, text: str, *, sure: bool = True) -> None:
        """A spoken answer: yes, no, or asked once more; never a yes by default, nor when
        Whisper is unsure of it (``sure``: a no needs no such care). To pay or sign, only a no
        is taken: the window stays open for a click (another person, or a video, may say yes)."""
        from orapheo.wake.names import answer_kind

        rules = get_rules(self.config.language)
        kind = answer_kind(text, rules, self.config.wake.name)
        if kind != "no" and getattr(question.action, "by_click", False):
            question.tries += 1
            if question.tries < ANSWER_TRIES:
                self._ask(question, rules.click_needed)
            return
        if kind == "yes" and not sure:
            log.info("Unsure yes: asked again")
            kind = None
        if kind is None:
            question.tries += 1
            if question.tries < ANSWER_TRIES:
                self._ask(question, rules.confirm_again)
                return
            if self.speaker is not None:
                self.speaker.say(rules.confirm_not_understood)
        question.by_voice = True
        with contextlib.suppress(concurrent.futures.InvalidStateError):
            question.future.set_result("yes" if kind == "yes" else "no")

    def _question_closed(self, question: Question) -> None:
        """Answered (voice or click), abandoned or cancelled: stop listening for it, and stop
        reading it when the answer came from the window."""
        with self._lock:
            if self._question is not question:
                return
            self._question = None
        wake = self._wake
        if wake is not None:
            wake.cancel_answer()
        if not question.by_voice and self.speaker is not None:
            self.speaker.stop()

    def _on_answer(self, result: AgentResult, request_id: int = 0, wake: bool = False) -> None:
        """``wake``: asked in hands-free mode; a request may follow without the name."""
        from orapheo.agent.journal import notification

        with self._lock:
            timer = self._fillers.pop(request_id, None)
        if timer is not None:
            timer.cancel()
        if result.cancelled and not result.actions:  # « laisse tomber » already answered
            self._on_status(
                Status(
                    Stage.RETRACTED,
                    text=result.request,
                    raw=result.request,
                    message=tr("abandonnée"),
                    command=True,
                )
            )
            return
        if result.cancelled:  # what was done before it stopped: shown, not read
            self._on_status(
                Status(Stage.ANSWER, message=notification(result), raw=result.request, command=True)
            )
            return

        self._on_status(
            Status(
                Stage.ANSWER,
                text=result.answer,
                message=notification(result),
                error=result.error,
                raw=result.request,
                latency_s=result.duration_s,
                command=True,
            )
        )
        if self.speaker is not None:
            from orapheo.tts import spoken_answer

            self.speaker.say(spoken_answer(result.answer, result.error))
        wake_listener = self._wake
        if wake and wake_listener is not None:
            wake_listener.follow_up()
