"""Application configuration, loaded from a TOML file with defaults for every value.

Default location: ``<user config dir>/orapheo/config.toml``
(``~/.config/orapheo/config.toml`` on Linux).
"""

from __future__ import annotations

import dataclasses
import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from orapheo.appdirs import config_dir, replace_file
from orapheo.translations import N_, tr

log = logging.getLogger(__name__)

API_KEY_ENV = "ORAPHEO_API_KEY"  # transcription API key
LLM_API_KEY_ENV = "ORAPHEO_LLM_API_KEY"
TTS_API_KEY_ENV = "ORAPHEO_TTS_API_KEY"  # online voices (Azure Speech)


@dataclass
class SttConfig:
    engine: Literal["local", "openai"] = "local"
    # Local engine (faster-whisper)
    model: str = "large-v3-turbo"
    device: str = "auto"  # auto | cuda | cpu
    compute_type: str = "auto"  # auto | float16 | int8 | ...
    beam_size: int = 5
    # OpenAI-compatible cloud engine (Groq, OpenRouter, local server…)
    api_base_url: str = "https://api.groq.com/openai/v1"
    api_model: str = "whisper-large-v3-turbo"
    api_key_file: str | None = None


@dataclass
class AudioConfig:
    input_device: str | None = None  # name (or part of it) of the microphone; None = system default
    max_capture_s: float = 300.0  # safety limit for a single capture
    # Microphone open while dictation is active: the sound chip does not fall asleep between
    # captures (the start of phrases was lost while it woke up).
    keep_open: bool = True
    preroll_s: float = 0.5  # with keep_open: audio from just before the key press, kept in memory


HOTKEYS = [
    ("KEY_RIGHTCTRL", N_("Ctrl droite")),
    ("KEY_RIGHTSHIFT", N_("Maj droite")),
    ("KEY_RIGHTALT", N_("AltGr")),
    ("KEY_RIGHTMETA", N_("Super droite")),
    ("KEY_COMPOSE", N_("Menu")),
    ("KEY_CAPSLOCK", N_("Verr. Maj")),
    ("KEY_SCROLLLOCK", N_("Arrêt défil.")),
    ("KEY_PAUSE", N_("Pause")),
    ("KEY_INSERT", N_("Inser")),
]


def key_label(name: str) -> str:
    """« Ctrl droite » for KEY_RIGHTCTRL; the evdev name for other keys."""
    label = dict(HOTKEYS).get(name)
    return tr(label) if label else name


@dataclass
class HotkeyConfig:
    dictation_key: str = "KEY_RIGHTCTRL"  # evdev key name
    command_key: str = "KEY_RIGHTSHIFT"  # voice commands for the agent; "" = disabled
    min_hold_s: float = 0.3  # shorter presses are ignored


@dataclass
class WakeConfig:
    """Hands-free mode: the assistant woken by its name (SPEC.md §4)."""

    # Off by default: in standby, the start of every utterance heard is transcribed (on this
    # computer, then forgotten) to look for the name.
    enabled: bool = False
    name: str = "Jason"
    # End of a request (SPEC.md §4.4): at each pause, the intonation (Smart Turn) and the text
    # tell whether the sentence is finished; the silence needed before sending it is then
    # end_finished_s (both say finished), end_doubt_s (one doubts), end_unfinished_s (both).
    end_finished_s: float = 1.0
    end_doubt_s: float = 2.5
    end_unfinished_s: float = 5.0
    # Speaking again this soon after sending takes the request back (if it has not acted yet)
    # and completes it; 0: never.
    catch_back_s: float = 1.0
    wait_after_name_s: float = 6.0  # the name alone: time left to start the request
    follow_up_s: float = 6.0  # after an answer, a request without the name; 0: never
    # A longer hands-free request is dropped, not sent (a conversation in the room caught after
    # a false wake; real requests last up to ~35 s); 0: only the audio safety limit.
    max_request_s: float = 45.0
    # Whisper model looking for the name (and judging the end of a request, hearing « oui »):
    # "" = the dictation's model when it is local on a GPU computing float16 (already loaded),
    # else "small" on this computer (an older GPU: 0.4 s instead of 1.3 s on a GTX 1050 Ti).
    model: str = ""
    # The name recognized in the user's voice, once recorded (« Écoute » tab, wake/voice.py):
    # found anywhere in a sentence and from afar, conversations not transcribed. Off, or not
    # recorded: the start of each utterance is transcribed.
    voice: bool = True
    # A sound when the name is heard in the user's voice (about a second after it).
    wake_tone: bool = True
    # Sounds when the name is heard by transcription and when the request is taken: off, they
    # come too late to help (the name is checked once the utterance ends).
    tones: bool = False
    # A streaming dictation (« Jason, dictée ») ends after this long without speech (the
    # sentence in progress typed); 0: only by « Jason, c'est fini », or a key.
    dictation_idle_s: float = 120.0
    # Commands without the name (« plus bas », « plus haut » said alone, wake/bare.py): "on"
    # presses their keys (Page suivante / précédente) in the window in front; "observe" only
    # notes the commands heard in the wake trace (orapheo journal --stats), for measurements.
    # Both transcribe the short utterances said alone (on this computer, then forgotten).
    bare_commands: Literal["off", "observe", "on"] = "off"
    # The words of these commands, chosen by the user (none: the language's, « plus haut »,
    # « plus bas »); several per command are possible.
    bare_phrases: dict[str, list[str]] = field(default_factory=lambda: {"pageup": [], "pagedown": []})


@dataclass
class InjectionConfig:
    # Linux: auto = uinput virtual keyboard if /dev/uinput is writable, else wtype.
    # Windows: auto = clipboard (pasted with Ctrl+V); sendinput = key by key.
    method: Literal["auto", "uinput", "wtype", "clipboard", "sendinput"] = "auto"
    xkb_layout: str | None = None  # keyboard layout (e.g. "fr"); None = detected
    xkb_variant: str | None = None  # e.g. "oss"
    key_delay_ms: float = 0.5  # pause between key events (uinput); 0 loses characters


@dataclass
class DictationConfig:
    punctuation: Literal["dictee", "auto"] = "dictee"
    vocabulary: list[str] = field(default_factory=list)  # names/terms to bias the transcription
    # « heard = written »: typed instead of these words, exactly as given (dictation/postprocess.py)
    replacements: list[str] = field(default_factory=list)
    nonbreaking_spaces: bool = True  # French typography: no-break spaces before ; : ! ? and inside « »
    typographic_apostrophe: bool = True  # ’ instead of '
    # Translated dictation: the dictated text translated into this language (« en », « de »…) by
    # the language model before it is typed (dictation/translate.py); empty: typed as said.
    translate_to: str = ""
    # Diagnostic: each streaming dictation's audio and transcription passes kept on this computer
    # (dictation/trace.py, ~/.local/state/orapheo/streams/, deleted after 14 days)
    record_streams: bool = False


@dataclass
class LlmConfig:
    """Language model interpreting voice commands (OpenAI-compatible chat API)."""

    api_base_url: str = "https://openrouter.ai/api/v1"
    # Tried in order: the next one is used when a model is saturated or unavailable.
    models: list[str] = field(
        # Bench 3.8 (39 tools, 9-10 December 2026): super-vl 97 %, 1.4 s; ultra 98 % but 3.0 s;
        # lightning 92 % last. muse-ember (100 %, 1.7 s) removed: no longer free since 16 December
        # 2026 (HTTP 404).
        default_factory=lambda: [
            "nvidia/nemotron-3.5-super-vl:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "nvidia/nemotron-3.5-lightning:free",
        ]
    )
    api_key_file: str | None = None
    # With OpenRouter: a model that has servers in Europe runs there (a little dearer: +10 % for
    # Claude Haiku), the others as before; the request still goes through OpenRouter (agent/eu.py)
    eu_servers: bool = False
    timeout_s: float = 30.0  # network: connecting, or silence between two pieces received
    answer_timeout_s: float = 90.0  # a model's whole answer, reasoning included: next model after
    max_turns: int = 15  # model calls per command (each may call tools: reading, acting, checking…)
    plan_max_turns: int = 40  # for a command the model planned in several steps (agent/plan.py)
    context_exchanges: int = 5  # recent exchanges given to the model (0: each request on its own)
    context_minutes: float = 10.0  # the conversation is forgotten after this long without requests
    # Frequent requests (the time, « ouvre le dossier Documents », « lance Writer »…) done at once,
    # without the model (agent/quick.py)
    quick_paths: bool = True


@dataclass
class TtsConfig:
    """Answers to voice commands read aloud (the ``tts`` extra must be installed)."""

    enabled: bool = True
    # Pocket TTS catalogue (« estelle », the only native French voice), an OpenRouter voice
    # (« openrouter/heygen-nadine », read with the language model's OpenRouter key: tts/openrouter.py)
    # or an Azure voice
    voice: str = "estelle"
    # Azure Speech voices (« fr-FR-DeniseNeural »): the text of the answers is sent to Microsoft.
    azure_region: str = ""  # region of the Speech resource, e.g. « francecentral »
    api_key_file: str | None = None  # its key (default: « tts-api-key » next to the config)
    fallback_voice: str = "estelle"  # Pocket TTS voice reading when the online voice fails
    output_device: str | None = None  # name (or part of it) of the speakers; None = system default
    threads: int = 4  # processor threads for the synthesis
    filler_delay_s: float = 3.0  # a waiting sentence (« Voyons voir… ») if no answer by then; 0: never
    # Speakers falling asleep without signal lose the first words of an answer: a faint low
    # tone is played from the start of a request until the answer is read, to wake them up.
    wake_signal_db: float = -40.0  # level (dBFS); 0 or below -90: none
    wake_signal_hz: float = 40.0


def _never_read() -> list[str]:
    # « keepass »: KeePassXC and KeePass (Windows: KeePass.exe)
    return ["keepass", "bitwarden", "1password", "seahorse", "kwalletmanager", "secrets", "enpass",
            "proton pass", "dashlane"]  # fmt: skip


@dataclass
class DesktopConfig:
    """The desktop seen by the assistant: windows read through accessibility, applications
    answering generic requests."""

    # Turn on the session's accessibility: programs started afterwards publish their content.
    read_windows: bool = True
    # Generic requests (« ouvre le navigateur ») by kind (desktop/recommended.py): an application
    # id, or "system" for the system default; unset: the recommended application if installed.
    apps: dict[str, str] = field(default_factory=dict)
    never_read: list[str] = field(default_factory=_never_read)  # programs never read (name or id)
    hide_background_tabs: bool = True  # titles of the tabs not shown are not sent to the model
    # Windows (pages) read only for their buttons, links and fields, never their text: a word of
    # their title. Pronote shows pupils' data (names, marks), not to be sent to an online model.
    buttons_only: list[str] = field(default_factory=lambda: ["pronote"])
    # Each request goes with the program and title of the window in front (desktop/context.py).
    window_context: bool = True
    # What a request opens only as a means (a search's tab, a page read) closed at its end
    # (agent/tidy.py); what the user wants to see stays.
    tidy_up: bool = True
    # A frame around the window the assistant reads, acts in or asks about (desktop/indicator.py).
    show_activity: bool = True
    # Applications driven through their own tools (connectors.py) in their window rather than
    # without one: their keys (« wordcraft »). Experimental: needs the application's agents on.
    app_windows: list[str] = field(default_factory=list)
    # Mail read and sent with Gmail in the browser, for this account (its address): the browser
    # keeps it signed in, the assistant never gets a password (gmailweb.py). Empty: the mail
    # application (Thunderbird).
    gmail: str = ""


@dataclass
class McpConfig:
    """Tool servers (Model Context Protocol)."""

    builtin: list[str] = field(
        default_factory=lambda: [
            "web", "files", "documents", "apps", "system", "processes", "session", "desktop", "mail",
        ]
    )  # fmt: skip  # servers shipped with the application
    # Other servers: [[mcp.servers]] tables with name, command, args (list) and env (table);
    # an application's tools are offered on demand (on_demand = true by default): description
    # (its line in the model's catalog), keywords (words naming it, its name by default) and
    # advice (told with its tools: when to prefer them).
    servers: list[dict[str, Any]] = field(default_factory=list)
    # servers of our catalog the user added (catalog.py: « gimp »), set up from there
    catalog: list[str] = field(default_factory=list)
    call_timeout_s: float = 60.0  # a PDF made by LibreOffice, a mail sent and checked


def _default_model_profiles() -> dict[str, dict[str, Any]]:
    # Models checked with spikes/bench_llm.py and bench_mcp.py: risky tools allowed, after confirmation.
    trusted = {"risky": "confirm"}
    return {
        "nvidia/nemotron-3.5-lightning:free": dict(trusted),
        "nvidia/nemotron-3.5-super-vl:free": dict(trusted),
        "nvidia/nemotron-3-ultra-550b-a55b:free": dict(trusted),
    }


@dataclass
class PermissionsConfig:
    """Tools allowed to each model: deny | confirm | allow (see agent/permissions.py).

    [permissions.models."vendor/model"] tables may set ``safe``, ``risky``, ``categories``
    (per tool server: files, apps, web…) and ``tools`` (per tool name); the most specific wins.
    """

    safe: str = "allow"  # for models without a profile
    risky: str = "deny"
    models: dict[str, dict[str, Any]] = field(default_factory=_default_model_profiles)
    # Per tool, for every model (a profile's ``tools`` and ``categories`` come first): reading a
    # window sends its content to the model's provider, so does the clipboard, which may hold a
    # password copied from a password manager that does not mark it; stopping programs, shutting down or
    # logging out can lose unsaved work, even with a model allowed every risky tool.
    tools: dict[str, str] = field(
        default_factory=lambda: {
            "read_window": "confirm",
            "get_clipboard": "confirm",
            "signal_process": "confirm",
            "power_action": "confirm",
        }
    )
    # In a window, a click or keys that send, delete or lose unsaved changes: asked each time,
    # even with every action allowed. Paying and signing always are (desktop/irreversible.py).
    confirm_irreversible: bool = True


# Languages the assistant is made for: voice commands, prompts and interface (i18n/, locale/)
SUPPORTED_LANGUAGES = ("fr", "en")
# Pocket TTS voice for a language: « estelle » is the only native French one
LANGUAGE_VOICES = {"fr": "estelle", "en": "cosette"}


def system_language() -> str:
    """The language of the system, when the assistant is made for it, else English: the
    first launch speaks the user's language (a Dutch system gets English)."""
    code = ""
    if os.name == "nt":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, len(buffer)):
                code = buffer.value  # « fr-FR »
        except (AttributeError, OSError):
            code = ""
    else:
        for name in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
            if value := os.environ.get(name, "").strip():
                code = value.split(":")[0]  # LANGUAGE: « nl:en »
                break
    language = code.replace("-", "_").split("_")[0].split(".")[0].lower()
    return language if language in SUPPORTED_LANGUAGES else "en"


CLAUDE_CODE_MODES = ("auto", "acceptEdits")


@dataclass
class ClaudeCodeConfig:
    """Work handed over by voice to the user's own Claude Code (agent/delegate.py)."""

    # Off until asked for: the project's files go to Anthropic, on the user's own Claude plan.
    enabled: bool = False
    # Its permission mode, nobody answering it: "auto" (it judges each action) or "acceptEdits"
    # (changes files, runs only the commands its own settings allow).
    mode: str = "auto"
    model: str = ""  # empty: the one chosen in Claude Code


@dataclass
class UpdateConfig:
    """New versions looked for on GitHub (update.py): the user is asked before installing."""

    # Every 12 hours, the address of github.com/oravard/orapheo's latest release is read (GitHub
    # sees the computer's address and « Orapheo/<version> »); never from the repository (uv run).
    check: bool = True


@dataclass
class Config:
    language: str = field(default_factory=system_language)
    stt: SttConfig = field(default_factory=SttConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    injection: InjectionConfig = field(default_factory=InjectionConfig)
    dictation: DictationConfig = field(default_factory=DictationConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    wake: WakeConfig = field(default_factory=WakeConfig)
    desktop: DesktopConfig = field(default_factory=DesktopConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    permissions: PermissionsConfig = field(default_factory=PermissionsConfig)
    claude_code: ClaudeCodeConfig = field(default_factory=ClaudeCodeConfig)
    update: UpdateConfig = field(default_factory=UpdateConfig)


def default_config_path() -> Path:
    return config_dir() / "config.toml"


def _build(cls: type, data: dict[str, Any], section: str) -> Any:
    """Instantiate a config dataclass from a TOML table, ignoring (and logging) unknown keys."""
    known = {f.name: f for f in dataclasses.fields(cls)}
    kwargs = {}
    for key, value in data.items():
        if key not in known:
            log.warning("Unknown config key ignored: %s%s", f"{section}." if section else "", key)
            continue
        sub = known[key].default_factory  # nested sections are dataclasses with a factory
        if isinstance(value, dict) and dataclasses.is_dataclass(sub):
            value = _build(sub, value, key)
        elif isinstance(value, dict) and sub is not dataclasses.MISSING:
            value = _merge(sub(), value)  # saved as differences from the default: merge back
        kwargs[key] = value
    return cls(**kwargs)


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path | None = None) -> Config:
    """Load the configuration; a missing file yields the defaults. What the application shows
    and says is translated into its language from now on (translations/)."""
    from orapheo.translations import set_language

    path = path or default_config_path()
    if not path.exists():
        config = _with_language_voice(Config())
    else:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
        config = _with_language_voice(_build(Config, data, ""), data.get("tts", {}))
    set_language(config.language)
    return config


def _with_language_voice(config: Config, tts: dict[str, Any] | None = None) -> Config:
    """The default voice is French: another language gets one of its own, unless the file
    (``tts``, its [tts] table) chose one."""
    tts = tts or {}
    voice = LANGUAGE_VOICES.get(config.language)
    if voice:
        if "voice" not in tts:
            config.tts.voice = voice
        if "fallback_voice" not in tts:
            config.tts.fallback_voice = voice
    return config


def save_config(config: Config, path: Path | None = None) -> Path:
    """Write the configuration, keeping the comments and layout of an existing file.

    Only values that differ from the defaults are written (and default or ``None`` values are
    removed), so that a later version's better defaults reach existing installations.
    """
    import tomlkit

    path = path or default_config_path()
    doc = tomlkit.parse(path.read_text(encoding="utf-8")) if path.exists() else tomlkit.document()
    defaults = Config()
    own = _with_language_voice(Config(language=config.language)).tts  # the language's own voice
    defaults.tts.voice, defaults.tts.fallback_voice = own.voice, own.fallback_voice
    _update_table(doc, dataclasses.asdict(config), dataclasses.asdict(defaults))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    # readable by the user only: a tool server's variables may hold keys ([[mcp.servers]] env)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tomlkit.dumps(doc))
    if os.name != "nt":
        os.chmod(tmp, 0o600)  # an older .tmp left behind keeps its mode
    replace_file(tmp, path)
    return path


def _update_table(table: Any, values: dict[str, Any], defaults: dict[str, Any]) -> None:
    import tomlkit

    for key, value in values.items():
        if isinstance(value, dict):
            if key not in table:
                table[key] = tomlkit.table()
            _update_table(table[key], value, defaults.get(key, {}))
            if not table[key]:
                table.pop(key)
        elif value is None or value == defaults.get(key):
            table.pop(key, None)
        elif table.get(key) != value:
            table[key] = value


def store_api_key(stt: SttConfig, key: str) -> Path:
    """Write the transcription API key to ``stt.api_key_file`` (default: next to the config).

    To be replaced by the system keyring (Secret Service / Windows Credential Manager).
    """
    stt.api_key_file = str(_write_key(stt.api_key_file, "api-key", key))
    return Path(stt.api_key_file)


def store_llm_api_key(llm: LlmConfig, key: str) -> Path:
    """Write the language model's API key to ``llm.api_key_file`` (default: next to the config)."""
    llm.api_key_file = str(_write_key(llm.api_key_file, "llm-api-key", key))
    return Path(llm.api_key_file)


def store_tts_api_key(tts: TtsConfig, key: str) -> Path:
    """Write the online voice's API key to ``tts.api_key_file`` (default: next to the config)."""
    tts.api_key_file = str(_write_key(tts.api_key_file, "tts-api-key", key))
    return Path(tts.api_key_file)


def _write_key(file: str | None, default_name: str, key: str) -> Path:
    """Write a key to a file readable by the user only."""
    path = Path(file).expanduser() if file else default_config_path().with_name(default_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key.strip() + "\n")
    os.chmod(path, 0o600)
    return path


def resolve_api_key(stt: SttConfig) -> str | None:
    """API key from the ORAPHEO_API_KEY environment variable, else from ``stt.api_key_file``."""
    return _read_key(API_KEY_ENV, stt.api_key_file)


def resolve_llm_api_key(llm: LlmConfig) -> str | None:
    """API key from the ORAPHEO_LLM_API_KEY environment variable, else from ``llm.api_key_file``."""
    return _read_key(LLM_API_KEY_ENV, llm.api_key_file)


def resolve_tts_api_key(tts: TtsConfig) -> str | None:
    """API key from the ORAPHEO_TTS_API_KEY environment variable, else from ``tts.api_key_file``."""
    return _read_key(TTS_API_KEY_ENV, tts.api_key_file)


def _read_key(env: str, file: str | None) -> str | None:
    # AIVC_…: the variable's name before the renaming (AIVoiceControl), still read
    if key := os.environ.get(env) or os.environ.get(env.replace("ORAPHEO_", "AIVC_", 1)):
        return key.strip()
    if file:
        return Path(file).expanduser().read_text(encoding="utf-8").strip()
    return None
