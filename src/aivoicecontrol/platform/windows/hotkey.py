"""Push-to-talk hotkey on Windows: a low-level keyboard hook (WH_KEYBOARD_LL).

The hook sees every key of the session, without grabbing it (the key still reaches the
applications). Only the hotkey and "another key was pressed" are used: other keys are neither
logged nor stored. Keys typed by a program (SendInput, our own typing included) are ignored.

Windows silently removes a hook that is slow to answer (``LowLevelHooksTimeout``): the hook
only queues the key, the push-to-talk logic and the callbacks run on another thread. Still, it
needs Python's lock, which a long import or a busy processor (transcription on a computer
without a graphics card) can hold back: dictation then stopped answering until the assistant
was restarted. The hook thread runs at high priority, and the hook is set again every
``REHOOK_S`` (the new one first, then the old one removed: no key missed).
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
from ctypes import wintypes

from aivoicecontrol.platform.base import Callback, HotkeyBackend, PlatformError
from aivoicecontrol.platform.ptt import KEY_DOWN, KEY_REPEAT, KEY_UP, PttEvent, PushToTalkFilter
from aivoicecontrol.platform.windows.keys import MODIFIERS, key_name, vk_code

log = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WM_QUIT = 0x0012
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
LLKHF_INJECTED = 0x10
WM_TIMER = 0x0113
REHOOK_S = 30.0
THREAD_PRIORITY_TIME_CRITICAL = 15


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KeyboardHook:
    """A low-level keyboard hook on its own thread (with the message loop it needs).
    ``on_key(vk, pressed, injected, time_ms)`` runs inside the hook: it must return at once."""

    def __init__(self, on_key) -> None:
        self.on_key = on_key
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._error: str | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="keyboard-hook", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        if self._error:
            raise PlatformError(self._error)

    def stop(self) -> None:
        if self._thread is None:
            return
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=2)
        self._thread = None

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        lresult = ctypes.c_ssize_t
        hookproc = ctypes.WINFUNCTYPE(lresult, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, hookproc, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = lresult
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        kernel32.GetCurrentThread.restype = wintypes.HANDLE
        kernel32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        def proc(n_code, w_param, l_param):
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                info = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                try:
                    self.on_key(
                        info.vkCode,
                        w_param in (WM_KEYDOWN, WM_SYSKEYDOWN),
                        bool(info.flags & LLKHF_INJECTED),
                        info.time,
                    )
                except Exception:
                    log.exception("Keyboard hook callback failed")
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        callback = hookproc(proc)  # kept alive for the hook's lifetime
        self._thread_id = kernel32.GetCurrentThreadId()
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)
        module = kernel32.GetModuleHandleW(None)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, callback, module, 0)
        if not hook:
            self._error = f"keyboard hook refused (error {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._ready.set()
        user32.SetTimer(None, 0, int(REHOOK_S * 1000), None)  # WM_TIMER in this thread's queue
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_TIMER:  # set again, in case Windows removed it
                    new = user32.SetWindowsHookExW(WH_KEYBOARD_LL, callback, module, 0)
                    if new:
                        user32.UnhookWindowsHookEx(hook)
                        hook = new
                    else:
                        log.warning("Keyboard hook not set again (error %d)", ctypes.get_last_error())
        finally:
            user32.UnhookWindowsHookEx(hook)


class WindowsHotkey(HotkeyBackend):
    def __init__(self, key_name: str = "KEY_RIGHTCTRL", min_hold_s: float = 0.3) -> None:
        code = vk_code(key_name)
        if code is None:
            raise PlatformError(f"Unknown key name: {key_name!r} (expected a name like KEY_RIGHTCTRL)")
        self._filter = PushToTalkFilter(code, min_hold_s)
        self._down: set[int] = set()  # keys held: Windows repeats their key-down
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._hook: KeyboardHook | None = None
        self._worker: threading.Thread | None = None
        self._handlers: dict[PttEvent, Callback] = {}
        self._on_other_key: Callback | None = None

    def start(
        self,
        on_start: Callback,
        on_finish: Callback,
        on_cancel: Callback,
        on_double_tap: Callback | None = None,
        on_other_key: Callback | None = None,
    ) -> None:
        if self._hook is not None:
            return
        self._handlers = {
            PttEvent.START: on_start,
            PttEvent.FINISH: on_finish,
            PttEvent.CANCEL: on_cancel,
            PttEvent.DOUBLE_TAP: on_double_tap or on_cancel,
        }
        self._on_other_key = on_other_key
        self._worker = threading.Thread(target=self._work, name="hotkey", daemon=True)
        self._worker.start()
        self._hook = KeyboardHook(lambda *key: self._queue.put(key))
        try:
            self._hook.start()
        except PlatformError:
            self._hook = None
            self._queue.put(None)
            raise

    def stop(self) -> None:
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
        if self._worker is not None:
            self._queue.put(None)
            self._worker.join(timeout=2)
            self._worker = None

    def _work(self) -> None:
        while (key := self._queue.get()) is not None:
            self.feed(*key)

    def feed(self, vk: int, pressed: bool, injected: bool, time_ms: int) -> None:
        """One key from the hook (on the worker thread)."""
        if vk == self._filter.key or vk in MODIFIERS:  # never the others: what is typed stays unknown
            log.debug(
                "Key %s %s%s", key_name(vk), "down" if pressed else "up", " (program)" if injected else ""
            )
        if injected:
            return  # typed by a program, our own typing included
        if pressed:
            state = KEY_REPEAT if vk in self._down else KEY_DOWN
            self._down.add(vk)
        else:
            state = KEY_UP
            self._down.discard(vk)
        if (
            self._on_other_key is not None
            and state == KEY_DOWN
            and vk != self._filter.key
            and vk not in MODIFIERS
        ):
            try:
                self._on_other_key()  # which key is neither kept nor logged
            except Exception:
                log.exception("Key callback failed")
        result = self._filter.feed(vk, state, time_ms / 1000)
        if result is not None:
            try:
                self._handlers[result]()
            except Exception:
                log.exception("Hotkey callback failed")


def capture_key(timeout_s: float = 10.0, cancel: threading.Event | None = None) -> str | None:
    """Wait for the next key pressed; its name (evdev naming, as in config.toml), or None."""
    cancel = cancel or threading.Event()
    pressed: queue.SimpleQueue = queue.SimpleQueue()
    hook = KeyboardHook(lambda vk, down, injected, _t: down and not injected and pressed.put(vk))
    hook.start()
    try:
        deadline = timeout_s
        while deadline > 0 and not cancel.is_set():
            try:
                return key_name(pressed.get(timeout=0.2))
            except queue.Empty:
                deadline -= 0.2
        return None
    finally:
        hook.stop()
