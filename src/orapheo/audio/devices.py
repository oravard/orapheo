"""Audio devices: the microphones offered, the one opened for a name, the list read again.

Windows shows each microphone several times, once per sound interface of PortAudio (MME,
DirectSound, WASAPI, WDM-KS), under the same name (MME cuts it at 31 characters). A name
then matched several devices: sounddevice gave up (device -1, « Invalid device »), whichever
entry of the list was chosen (seen on a Razer Seiren V3 Mini, 16 December 2026). So under
Windows one entry per microphone is offered (WASAPI's names, whole), and a name is opened
through one interface only, the first that has it: MME, then DirectSound, then WASAPI (MME and
DirectSound take any rate; WASAPI only the device's own, which the recorder then falls back
to). WDM-KS is never used: it talks to the driver directly, fails when the microphone is in
use, and shows only some devices. A name found nowhere (a microphone unplugged, a remote
desktop session where Windows gives only the remote computer's microphone): the system's
default microphone, said in the log. In a remote desktop session, a stream giving only exact
zeros is left open (the remote computer's microphone starts once it is open).

PortAudio reads the list of devices once, when it starts. After a suspend, a USB microphone
comes back as a new device: the list kept gives « Invalid device » or « A device ID has been
used that is out of range » for every microphone, the default one included, until the
application is restarted. :func:`refresh` reads it again, only when no stream of this process
is open (PortAudio closes them all): streams are counted by :func:`opened` / :func:`closed`.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

log = logging.getLogger(__name__)

REFRESH_MIN_S = 3.0  # the list is not read again more often than this
WINDOWS_OPEN_ORDER = ("MME", "Windows DirectSound", "Windows WASAPI")
WINDOWS_LIST_ORDER = ("Windows WASAPI", "Windows DirectSound", "MME")
MME_NAME_LEN = 31  # MME cuts names at 31 characters
# Entries standing for « the default microphone », not a microphone (Windows, English or French)
ALIASES = {
    "microsoft sound mapper - input",
    "mappeur de sons microsoft - input",
    "primary sound capture driver",
    "pilote de capture audio principal",
}
_GENERIC = {"default", "sysdefault", "pipewire", "pulse", "dmix", "dsnoop"}

_lock = threading.Lock()
_open = 0  # streams of this process open now
_refreshed_at = -REFRESH_MIN_S


def opened() -> None:
    global _open
    with _lock:
        _open += 1


def closed() -> None:
    global _open
    with _lock:
        _open = max(0, _open - 1)


def refresh(clock=time.monotonic) -> bool:
    """Read the list of devices again (after a suspend, a microphone plugged…). Done only when
    no stream is open, and not more than once every ``REFRESH_MIN_S``. True when done."""
    global _refreshed_at
    import sounddevice as sd

    terminate, initialize = getattr(sd, "_terminate", None), getattr(sd, "_initialize", None)
    if terminate is None or initialize is None:
        return False
    with _lock:
        now = clock()
        if _open or now - _refreshed_at < REFRESH_MIN_S:
            return False
        _refreshed_at = now
        try:
            terminate()
            initialize()
        except Exception as exc:
            log.warning("Audio devices not read again: %s", exc)
            return False
    log.info("Audio devices read again")
    return True


def remote_session() -> bool:
    """This program runs in a remote desktop session (Windows: RDP)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.GetSystemMetrics(0x1000))  # SM_REMOTESESSION
    except Exception:
        return False


def _inputs(sd) -> list[tuple[int, str, str]]:
    """(index, name, interface) of the input devices."""
    apis = [a["name"] for a in sd.query_hostapis()]
    return [
        (i, d["name"], apis[d["hostapi"]])
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]


def microphone_names() -> list[str]:
    """Names of the microphones worth offering, each once."""
    try:
        import sounddevice as sd

        if sys.platform == "win32":
            inputs = _inputs(sd)
            for api in WINDOWS_LIST_ORDER:
                names = [n for _, n, a in inputs if a == api and n.lower() not in ALIASES]
                if names:
                    return list(dict.fromkeys(names))
            return []
        names = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]
    except Exception:
        return []
    # With PipeWire/PulseAudio, the sound server's sources are listed and raw ALSA devices
    # ("… (hw:2,0)", which would lock the microphone for other applications) are hidden.
    names = [n for n in names if n not in _GENERIC]
    return [n for n in names if "(hw:" not in n] or names


def _same(listed: str, api: str, name: str) -> bool:
    listed, name = listed.lower(), name.lower()
    if listed == name:
        return True
    return api == "MME" and len(listed) == MME_NAME_LEN and name.startswith(listed)


def find_input(name: str | int | None) -> str | int | None:
    """What to give PortAudio for the microphone ``name`` (or part of a name): under Windows,
    the index of that microphone through one interface; ``None`` (the default microphone) when
    it is nowhere. Elsewhere the name itself (sounddevice finds it)."""
    if not isinstance(name, str) or not name or sys.platform != "win32":
        return name
    import sounddevice as sd

    inputs = _inputs(sd)
    for match in (_same, lambda listed, api, name: name.lower() in listed.lower()):
        for api in WINDOWS_OPEN_ORDER:
            found = [i for i, n, a in inputs if a == api and match(n, a, name)]
            if len(found) == 1:
                return found[0]
    log.warning("Microphone %r not found: the default microphone is used", name)
    return None
