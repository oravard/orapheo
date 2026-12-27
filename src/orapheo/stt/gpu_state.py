"""Notice a laptop GPU left in its low-power state while plugged in.

Seen on a laptop (RTX 2050, December 2026): run on battery then plugged in again, the card kept
its memory at 810 MHz instead of 7001, even fully busy, and a sentence took 4 to 7 s to
transcribe instead of 0.6 s. A driver fault known on other laptops
(github.com/NVIDIA/open-gpu-kernel-modules/issues/1584); restarting nvidia-powerd frees the card
at times, not always.

The card is read through NVML (the driver's own library, nothing to install), right after a
slow transcription: a healthy card is then still at full speed (it slows down after a few
seconds without work).
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

SLOW_S = 2.0  # a shorter transcription is not worth a look (0.6 s usual, 4 s on a held back card)
LOW_CLOCK = 0.5  # memory clock below this share of its maximum: held back
CONFIRMATIONS = 2  # slow transcriptions in a row before saying it

_CLOCK_MEM = 2  # NVML_CLOCK_MEM
_POWER_AC = 0  # NVML_POWER_SOURCE_AC
_THERMAL = 0x20 | 0x40  # software and hardware thermal slowdown


@dataclass(frozen=True)
class GpuState:
    memory_mhz: int
    max_memory_mhz: int
    plugged_in: bool
    too_hot: bool  # slowed down by its temperature: another problem

    @property
    def held_back(self) -> bool:
        """Slow for no good reason: neither on battery nor too hot."""
        low = self.memory_mhz < LOW_CLOCK * self.max_memory_mhz
        return low and self.plugged_in and not self.too_hot


def read_gpu_state() -> GpuState | None:
    """The NVIDIA card's state; None when unknown, or with several cards (which one computes?)."""
    return _ask_card(_read)


def gpu_name() -> str | None:
    """« NVIDIA GeForce RTX 2050 »; None when unknown, or with several cards."""
    return _ask_card(_read_name)


def gpu_memory_gb() -> float | None:
    """All the card's memory; None when unknown, or with several cards."""
    return _ask_card(_read_memory)


def _ask_card[T](read: Callable[[ctypes.CDLL, ctypes.c_void_p], T | None]) -> T | None:
    """``read(nvml, device)`` on the only card."""
    try:
        if sys.platform == "win32":
            nvml = ctypes.WinDLL("nvml.dll")
        else:
            nvml = ctypes.CDLL("libnvidia-ml.so.1")
        if nvml.nvmlInit_v2() != 0:
            return None
    except (OSError, AttributeError):
        return None
    try:
        count = ctypes.c_uint()
        if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or count.value != 1:
            return None
        device = ctypes.c_void_p()
        if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(device)) != 0:
            return None
        return read(nvml, device)
    except (OSError, AttributeError):  # an older driver without one of the functions
        return None
    finally:
        nvml.nvmlShutdown()


def _read_name(nvml, device: ctypes.c_void_p) -> str | None:
    name = ctypes.create_string_buffer(96)  # NVML_DEVICE_NAME_V2_BUFFER_SIZE
    if nvml.nvmlDeviceGetName(device, name, len(name)) != 0:
        return None
    return name.value.decode(errors="replace") or None


class _Memory(ctypes.Structure):  # nvmlMemory_t
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("total", "free", "used")]


def _read_memory(nvml, device: ctypes.c_void_p) -> float | None:
    memory = _Memory()
    if nvml.nvmlDeviceGetMemoryInfo(device, ctypes.byref(memory)) != 0:
        return None
    return memory.total / 1e9


def _read(nvml, device: ctypes.c_void_p) -> GpuState | None:
    clock, highest, source = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    reasons = ctypes.c_ulonglong()
    done = (
        nvml.nvmlDeviceGetClockInfo(device, _CLOCK_MEM, ctypes.byref(clock)),
        nvml.nvmlDeviceGetMaxClockInfo(device, _CLOCK_MEM, ctypes.byref(highest)),
        nvml.nvmlDeviceGetPowerSource(device, ctypes.byref(source)),
        nvml.nvmlDeviceGetCurrentClocksThrottleReasons(device, ctypes.byref(reasons)),
    )
    if any(done):
        return None
    return GpuState(clock.value, highest.value, source.value == _POWER_AC, bool(reasons.value & _THERMAL))


def has_powerd() -> bool:
    """The driver's power service runs: restarting it may free the card."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        command = ["systemctl", "is-active", "--quiet", "nvidia-powerd"]
        return subprocess.run(command, timeout=2, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class GpuWatch:
    """Told of each local transcription on the GPU; says once when the card is held back."""

    def __init__(self, read: Callable[[], GpuState | None] = read_gpu_state) -> None:
        self._read = read
        self._seen = 0  # slow transcriptions in a row with the card held back
        self._told = False

    def transcribed(self, stt_s: float) -> bool:
        """True when the user is to be told, once until the card has recovered."""
        if stt_s < SLOW_S:
            self._seen, self._told = 0, False
            return False
        state = self._read()
        log.info("Slow transcription (%.1f s), GPU: %s", stt_s, state)
        if state is None or not state.held_back:
            self._seen = 0
            return False
        self._seen += 1
        if self._told or self._seen < CONFIRMATIONS:
            return False
        self._told = True
        return True
