"""Where the user stopped in the guide, to start again there (``wizard.json``, state folder), and
whether Orapheo opens it when it starts: at its very first launch only."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from orapheo.appdirs import replace_file, state_dir

log = logging.getLogger(__name__)


@dataclass
class WizardState:
    page: str = ""  # the page shown last; "": never opened, or finished
    silent: bool = False  # the guide's voice cut by the user
    finished: bool = False  # to its end, or left for Orapheo itself: no longer opened by itself
    reopen: bool = False  # closed to open the session again: goes on at the next start


class Opening(Enum):
    """What a start of Orapheo does with the guide."""

    NO = "no"
    FIRST = "first"  # nothing was ever done here: the guide opens
    GO_ON = "go on"  # it was closed on its own advice: it opens where it was
    ASK = "ask"  # it was closed on the way: offered


# Left by Orapheo once it has been used. Not config.toml: the Windows installer writes one.
USED = ("actions.jsonl", "wake.jsonl", "update.json", "tasks.json")
DICTATIONS = "latency.csv"  # the guide's own dictation writes there too


def opening(path: Path | None = None) -> Opening:
    path = path or default_path()
    if any((path.parent / name).exists() for name in USED):
        return Opening.NO  # an update, or the guide opened later from the menu
    if not path.exists():
        return Opening.NO if (path.parent / DICTATIONS).exists() else Opening.FIRST
    state = load(path)
    if state.finished or not state.page:
        return Opening.NO
    return Opening.GO_ON if state.reopen else Opening.ASK


def default_path() -> Path:
    return state_dir() / "wizard.json"


def load(path: Path | None = None) -> WizardState:
    try:
        data = json.loads((path or default_path()).read_text(encoding="utf-8"))
        return WizardState(
            str(data["page"]), bool(data["silent"]), bool(data["finished"]), bool(data.get("reopen"))
        )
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
