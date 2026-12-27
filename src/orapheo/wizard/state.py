"""Where the user stopped in the guide, to start again there (``wizard.json``, state folder)."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from orapheo.appdirs import replace_file, state_dir

log = logging.getLogger(__name__)


@dataclass
class WizardState:
    page: str = ""  # the page shown last; "": never opened, or finished
    silent: bool = False  # the guide's voice cut by the user
    finished: bool = False


def default_path() -> Path:
    return state_dir() / "wizard.json"


def load(path: Path | None = None) -> WizardState:
    try:
        data = json.loads((path or default_path()).read_text(encoding="utf-8"))
        return WizardState(str(data["page"]), bool(data["silent"]), bool(data["finished"]))
    except FileNotFoundError:
        return WizardState()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("State of the guide unreadable, started again: %s", exc)
        return WizardState()


def save(state: WizardState, path: Path | None = None) -> None:
    path = path or default_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state)), encoding="utf-8")
        replace_file(tmp, path)
    except OSError as exc:  # the guide goes on, it will only start again from the beginning
        log.warning("State of the guide not saved: %s", exc)
