import os

import pytest

# Tests must never reach the desktop session: Qt would register tray icons on the real panel
# (COSMIC then keeps a grey ghost for each one) and send real notifications. Set before any
# Qt import; subprocesses (MCP test servers) inherit it too.
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/orapheo-tests"
# Nor the compositor: the window list and window activation (desktop/wayland.py).
os.environ["WAYLAND_DISPLAY"] = "/nonexistent/orapheo-tests-wayland"
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # forced: the desktop session may set "wayland;xcb"
# On Windows, the window list is asked to Windows itself: kept away too (desktop/wayland.py).
os.environ["ORAPHEO_TESTS_NO_DESKTOP"] = "1"


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path, monkeypatch):
    """Keep the latency log (and any other state file) out of the user's real state directory."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Nor the user's data: their recording of the assistant's name (wake/voice.py).
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    # Nor the running service's local channel (control.py): a started service would take it.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    # Nor their configuration: keys, macros, quick commands (default paths beside config.toml).
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Nor their cache (LibreOffice's profile for conversions, the connectors' servers).
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("ORAPHEO_HOME", raising=False)
    # The default language follows the system's (config.system_language): French in tests.
    for name in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "fr_FR.UTF-8")


@pytest.fixture(autouse=True)
def french_texts():
    """Texts shown and said in French (the code's own), whatever a test loaded."""
    from orapheo.translations import set_language

    set_language("fr")
    yield
    set_language("fr")


@pytest.fixture(autouse=True)
def no_real_graphics_card(monkeypatch):
    """The settings window looks for this computer's card and models (stt/speed.py)."""
    from orapheo.stt import speed
    from orapheo.stt.local import Gpu

    monkeypatch.setattr(speed, "facts", lambda models: speed.Facts(Gpu(False), None, frozenset()))


@pytest.fixture(autouse=True)
def nothing_opened_on_windows(monkeypatch):
    """On Windows, never open a file or a link on the real desktop (« mailto: » opened a
    « how do you want to open this » window once): a test meaning to open asks it of a fake."""
    if os.name == "nt":

        def refuse(target, *args, **kwargs):
            raise AssertionError(f"test opening {target} on the real desktop")

        monkeypatch.setattr(os, "startfile", refuse)


class FakeSpeaker:
    """Records what would be read aloud; ``sounding``: audio was just played."""

    def __init__(self):
        self.said, self.stops, self.closed, self.sounding = [], 0, False, False
        self.fillers = []
        self.wakes = 0  # audio output woken up ahead of an answer

    def wake_output(self):
        self.wakes += 1

    def start(self):
        pass

    fillers: list

    def say(self, text, *, filler=False):
        if filler:
            self.fillers.append(text)
        elif text:
            self.said.append(text)
        return True

    def stop(self):
        self.stops += 1
        return self.sounding

    def close(self):
        self.closed = True

    busy = False


@pytest.fixture(autouse=True)
def tones(monkeypatch):
    """Never play a sound on the real speakers: the sounds asked for."""
    from orapheo.audio import tones as module

    played = []
    monkeypatch.setattr(module, "play", lambda kind, device=None: played.append(kind))
    return played


@pytest.fixture(autouse=True)
def speakers(monkeypatch):
    """Never load the real voice (PyTorch, a download the first time): the speakers created."""
    import orapheo.tts as tts
    from orapheo.tts import pocket

    made = []

    def create(config):
        made.append(FakeSpeaker())
        return made[-1]

    monkeypatch.setattr(tts, "create_speaker", create)
    monkeypatch.setattr(pocket, "available", lambda: True)
    return made
