"""Application configuration, loaded from a TOML file with defaults for every value.

Default location: ``<user config dir>/aivoicecontrol/config.toml``
(``~/.config/aivoicecontrol/config.toml`` on Linux).
"""

from __future__ import annotations

import dataclasses
import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from platformdirs import user_config_path

log = logging.getLogger(__name__)

API_KEY_ENV = "AIVC_API_KEY"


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


@dataclass
class HotkeyConfig:
    dictation_key: str = "KEY_RIGHTCTRL"  # evdev key name
    min_hold_s: float = 0.3  # shorter presses are ignored


@dataclass
class InjectionConfig:
    # auto: uinput virtual keyboard if /dev/uinput is writable, else wtype
    method: Literal["auto", "uinput", "wtype"] = "auto"
    xkb_layout: str | None = None  # keyboard layout (e.g. "fr"); None = detected
    xkb_variant: str | None = None  # e.g. "oss"
    key_delay_ms: float = 2.0  # pause between key events (uinput)


@dataclass
class DictationConfig:
    punctuation: Literal["dictee", "auto"] = "dictee"
    vocabulary: list[str] = field(default_factory=list)  # names/terms to bias the transcription
    nonbreaking_spaces: bool = True  # French typography: no-break spaces before ; : ! ? and inside « »
    typographic_apostrophe: bool = True  # ’ instead of '


@dataclass
class Config:
    language: str = "fr"
    stt: SttConfig = field(default_factory=SttConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    injection: InjectionConfig = field(default_factory=InjectionConfig)
    dictation: DictationConfig = field(default_factory=DictationConfig)


def default_config_path() -> Path:
    return user_config_path("aivoicecontrol") / "config.toml"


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
        kwargs[key] = value
    return cls(**kwargs)


def load_config(path: Path | None = None) -> Config:
    """Load the configuration; a missing file yields the defaults."""
    path = path or default_config_path()
    if not path.exists():
        return Config()
    with path.open("rb") as fh:
        return _build(Config, tomllib.load(fh), "")


def resolve_api_key(stt: SttConfig) -> str | None:
    """API key from the AIVC_API_KEY environment variable, else from ``stt.api_key_file``."""
    if key := os.environ.get(API_KEY_ENV):
        return key.strip()
    if stt.api_key_file:
        return Path(stt.api_key_file).expanduser().read_text(encoding="utf-8").strip()
    return None
