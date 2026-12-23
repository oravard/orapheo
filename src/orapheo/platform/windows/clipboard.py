"""Typing on Windows by pasting: the text goes through the clipboard, then Ctrl+V.

Typed key by key, text arrives garbled in an application lagging behind (Windows 11 Notepad):
it reads the modifiers and Unicode characters when it gets to a key, not as they were when the
key was sent (« 2026 » becomes « éàé- », « » vanish). One Ctrl+V does not depend on that.

The text is offered on the clipboard without its data (delayed rendering): Windows asks for it
when the application in front pastes, so we know the paste was done. Ctrl is held until then
(released earlier, a lagging application would see V alone). The previous clipboard contents
are put back a moment after the last paste, unless someone copied something in between. The
dictated text is kept out of the clipboard history and cloud clipboard.

A line break and a tab are the Enter and Tab keys, as on Linux (Enter sends a chat message).
"""

from __future__ import annotations

import ctypes
import logging
import re
import struct
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from typing import Protocol

from orapheo.platform.base import PlatformError, TextInjector
from orapheo.platform.windows.sendinput import (
    KEYEVENTF_KEYUP,
    VK_LCONTROL,
    VK_RETURN,
    VK_TAB,
    SendInputInjector,
)

log = logging.getLogger(__name__)

VK_V = 0x56
PASTE_WAIT_S = 2.0  # for the application in front to paste
# The text read by another program first (VirtualBox's clipboard sharing, a clipboard manager):
# the application then pastes it without asking us, so we never learn when; Ctrl is released
# after this (held 2 s, it turned the user's next keys into shortcuts).
READ_ELSEWHERE_WAIT_S = 0.3
OFFER_TRIES = 3  # another program taking the clipboard back right after us (VirtualBox)
OWNED_SETTLE_S = 0.03
RESTORE_AFTER_S = 1.0  # after the last paste, the previous clipboard contents come back


class Clipboard(Protocol):
    def snapshot(self) -> list[tuple[int, bytes]]: ...

    def offer(self, text: str, paster_pid: int) -> None: ...

    def wait_taken(self, timeout_s: float) -> bool: ...

    def rendered_elsewhere(self) -> str: ...

    def owned(self) -> bool: ...

    def owner_name(self) -> str: ...

    def restore(self, saved: list[tuple[int, bytes]]) -> None: ...


class ClipboardInjector(TextInjector):
    def __init__(
        self,
        keys: SendInputInjector,
        clipboard: Clipboard | None = None,
        *,
        front_pid: Callable[[], int] | None = None,
        timer: Callable[[float, Callable[[], None]], threading.Timer] = threading.Timer,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.keys = keys
        self._clipboard = clipboard or WindowsClipboard()
        self._front_pid = front_pid or _front_pid
        self._timer = timer
        self._sleep = sleep
        self._restore_timer: threading.Timer | None = None
        self._saved: list[tuple[int, bytes]] | None = None
        self._lock = threading.Lock()

    def type_text(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            if self._restore_timer is not None:
                self._restore_timer.cancel()
            try:
                for piece in re.split(r"([\n\t])", text.replace("\r", "")):
                    if piece in ("\n", "\t"):
                        self.keys.press_keys([VK_RETURN if piece == "\n" else VK_TAB])
                    elif piece:
                        self._paste(piece)
            finally:
                if self._saved is not None:
                    self._restore_timer = self._timer(RESTORE_AFTER_S, self._restore)
                    self._restore_timer.daemon = True
                    self._restore_timer.start()

    def delete_backward(self, count: int) -> None:
        self.keys.delete_backward(count)

    def press_keys(self, keys: list[int]) -> None:
        self.keys.press_keys(keys)

    def _paste(self, text: str) -> None:
        """Paste ``text``; typed key by key when the clipboard cannot be kept for it (another
        program holds it, or takes it back at once: Ctrl+V would paste *its* contents, an
        old text)."""
        try:
            if self._saved is None or not self._clipboard.owned():  # someone copied since: theirs
                self._saved = self._clipboard.snapshot()
            for _ in range(OFFER_TRIES):
                self._clipboard.offer(text, self._front_pid())
                self._sleep(OWNED_SETTLE_S)
                if self._clipboard.owned():
                    break
                log.warning("Clipboard taken back at once by %s", self._clipboard.owner_name())
            else:
                raise PlatformError("presse-papiers repris par un autre programme")
        except PlatformError as exc:
            log.warning("Text typed key by key instead of pasted: %s", exc)
            self.keys.type_text(text)
            return
        self.keys.send_events([(VK_LCONTROL, 0, 0), (VK_V, 0, 0), (VK_V, 0, KEYEVENTF_KEYUP)])
        try:
            self._wait_pasted()
        finally:
            self._release_ctrl()
        if not self._clipboard.owned():
            log.warning("Clipboard taken by %s during the paste", self._clipboard.owner_name())

    def _wait_pasted(self) -> None:
        if self._clipboard.wait_taken(READ_ELSEWHERE_WAIT_S):
            return
        if reader := self._clipboard.rendered_elsewhere():
            log.warning("Clipboard text read by %s before the window in front", reader)
            return
        if not self._clipboard.wait_taken(PASTE_WAIT_S - READ_ELSEWHERE_WAIT_S):
            log.warning("The window in front did not paste within %.0f s", PASTE_WAIT_S)

    def _release_ctrl(self) -> None:
        for attempt in range(3):  # never leave Ctrl down: every key would become a shortcut
            try:
                self.keys.send_events([(VK_LCONTROL, 0, KEYEVENTF_KEYUP)])
                return
            except PlatformError as exc:
                log.error("Ctrl not released (attempt %d): %s", attempt + 1, exc)
                self._sleep(0.05)

    def _restore(self) -> None:
        with self._lock:
            if self._saved is not None and self._clipboard.owned():
                try:
                    self._clipboard.restore(self._saved)
                except PlatformError as exc:
                    log.warning("Previous clipboard contents not put back: %s", exc)
            self._saved = None


# --- Windows calls --------------------------------------------------------------------------

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
WM_RENDERFORMAT, WM_RENDERALLFORMATS, WM_DESTROYCLIPBOARD = 0x0305, 0x0306, 0x0307
HWND_MESSAGE = -3
# Handles that are not memory blocks (bitmaps, metafiles…): not saved. Images also come as
# CF_DIB, from which Windows makes the bitmap again.
_GDI_FORMATS = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E} | set(range(0x300, 0x400))
_NOT_KEPT = (  # recognized by Windows' clipboard history and by clipboard managers
    ("ExcludeClipboardContentFromMonitorProcessing", b"\0"),
    ("CanIncludeInClipboardHistory", b"\0\0\0\0"),
    ("CanUploadToCloudClipboard", b"\0\0\0\0"),
    ("Clipboard Viewer Ignore", b"\0"),
)

LRESULT = ctypes.c_ssize_t
WNDPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(  # CFUNCTYPE: imported off Windows
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _dlls():
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, args, res in (
        ("OpenClipboard", [wintypes.HWND], wintypes.BOOL),
        ("CloseClipboard", [], wintypes.BOOL),
        ("EmptyClipboard", [], wintypes.BOOL),
        ("SetClipboardData", [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE),
        ("GetClipboardData", [wintypes.UINT], wintypes.HANDLE),
        ("EnumClipboardFormats", [wintypes.UINT], wintypes.UINT),
        ("RegisterClipboardFormatW", [wintypes.LPCWSTR], wintypes.UINT),
        ("GetClipboardOwner", [], wintypes.HWND),
        ("GetOpenClipboardWindow", [], wintypes.HWND),
        ("GetForegroundWindow", [], wintypes.HWND),
        ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("RegisterClassW", [ctypes.POINTER(_WNDCLASSW)], wintypes.ATOM),
        (
            "CreateWindowExW",
            [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
            + [ctypes.c_int] * 4
            + [wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID],
            wintypes.HWND,
        ),
        ("DefWindowProcW", [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
        (
            "GetMessageW",
            [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT],
            wintypes.BOOL,
        ),
        ("DispatchMessageW", [ctypes.POINTER(wintypes.MSG)], LRESULT),
    ):
        getattr(u, name).argtypes, getattr(u, name).restype = args, res
    for name, args, res in (
        ("GlobalAlloc", [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL),
        ("GlobalLock", [wintypes.HGLOBAL], wintypes.LPVOID),
        ("GlobalUnlock", [wintypes.HGLOBAL], wintypes.BOOL),
        ("GlobalSize", [wintypes.HGLOBAL], ctypes.c_size_t),
        ("GlobalFree", [wintypes.HGLOBAL], wintypes.HGLOBAL),
        ("GetModuleHandleW", [wintypes.LPCWSTR], wintypes.HMODULE),
        ("GetCurrentThreadId", [], wintypes.DWORD),
    ):
        getattr(k, name).argtypes, getattr(k, name).restype = args, res
    return u, k


def _pid_of(u, hwnd) -> int:
    pid = wintypes.DWORD()
    if hwnd:
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _program(pid: int) -> str:
    """« VBoxTray » for the logs (never the text)."""
    from orapheo.platform.windows.desktop import program_of

    try:
        return program_of(pid) or f"processus {pid}"
    except OSError:
        return f"processus {pid}"


def _front_pid() -> int:
    u, _ = _dlls()
    return _pid_of(u, u.GetForegroundWindow())


class WindowsClipboard:
    """Clipboard owned by a hidden window on its own thread, which hands the text over when
    an application pastes (WM_RENDERFORMAT)."""

    def __init__(self) -> None:
        self._u, self._k = _dlls()
        self._text = ""
        self._paster_pid = 0
        self._read_by = ""
        self._taken = threading.Event()
        self._hwnd = None
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="clipboard", daemon=True)
        self._thread.start()
        ready.wait(5)
        if not self._hwnd:
            raise PlatformError("presse-papiers inutilisable (fenêtre non créée)")

    def _run(self, ready: threading.Event) -> None:
        u, k = self._u, self._k
        self._proc = WNDPROC(self._window_proc)  # kept alive with the window
        hinst = k.GetModuleHandleW(None)
        # A class per clipboard object: a registered class keeps the procedure of the first one
        name = f"OrapheoClipboard{id(self):x}"
        cls = _WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName=name)
        u.RegisterClassW(ctypes.byref(cls))
        self._hwnd = u.CreateWindowExW(
            0, cls.lpszClassName, None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None
        )
        ready.set()
        if not self._hwnd:
            return
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))

    def _window_proc(self, hwnd, message, w_param, l_param):
        if message == WM_RENDERFORMAT and w_param == CF_UNICODETEXT:
            data = self._text.encode("utf-16-le") + b"\0\0"
            if not self._set(CF_UNICODETEXT, data):
                log.warning("Clipboard text not handed over (error %d)", ctypes.get_last_error())
            asker = _pid_of(self._u, self._u.GetOpenClipboardWindow())
            if not self._paster_pid or not asker or asker == self._paster_pid:
                self._taken.set()
            else:  # VirtualBox's clipboard sharing, a clipboard manager: not the application pasting
                self._read_by = _program(asker)
            return 0
        if message in (WM_RENDERALLFORMATS, WM_DESTROYCLIPBOARD):
            return 0
        return self._u.DefWindowProcW(hwnd, message, w_param, l_param)

    def _set(self, fmt: int, data: bytes) -> bool:
        k = self._k
        handle = k.GlobalAlloc(GMEM_MOVEABLE, max(len(data), 1))
        if not handle:
            return False
        pointer = k.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        k.GlobalUnlock(handle)
        if not self._u.SetClipboardData(fmt, handle):
            k.GlobalFree(handle)
            return False
        return True

    def _open(self) -> None:
        for _ in range(50):  # another program may have it open for a moment
            if self._u.OpenClipboard(self._hwnd):
                return
            threading.Event().wait(0.01)
        raise PlatformError("presse-papiers occupé par un autre programme")

    def snapshot(self) -> list[tuple[int, bytes]]:
        u, k = self._u, self._k
        saved = []
        self._open()
        try:
            fmt = 0
            while fmt := u.EnumClipboardFormats(fmt):
                if fmt in _GDI_FORMATS or not (handle := u.GetClipboardData(fmt)):
                    continue
                pointer = k.GlobalLock(handle)
                if pointer:
                    saved.append((fmt, ctypes.string_at(pointer, k.GlobalSize(handle))))
                    k.GlobalUnlock(handle)
        finally:
            u.CloseClipboard()
        return saved

    def offer(self, text: str, paster_pid: int) -> None:
        u = self._u
        self._text, self._paster_pid, self._read_by = text, paster_pid, ""
        self._taken.clear()
        self._open()
        try:
            u.EmptyClipboard()
            u.SetClipboardData(CF_UNICODETEXT, None)  # delayed: rendered when pasted
            for name, data in _NOT_KEPT:
                self._set(u.RegisterClipboardFormatW(name), data)
        finally:
            u.CloseClipboard()

    def wait_taken(self, timeout_s: float) -> bool:
        return self._taken.wait(timeout_s)

    def rendered_elsewhere(self) -> str:
        """The program that read the text instead of the window in front, '' if none."""
        return self._read_by

    def owned(self) -> bool:
        return bool(self._hwnd) and self._u.GetClipboardOwner() == self._hwnd

    def owner_name(self) -> str:
        return _program(_pid_of(self._u, self._u.GetClipboardOwner())) or "aucun programme"

    def restore(self, saved: list[tuple[int, bytes]]) -> None:
        self._open()
        try:
            self._u.EmptyClipboard()
            for fmt, data in saved:
                self._set(fmt, data)
        finally:
            self._u.CloseClipboard()


# --- reading and copying, for the assistant's tools ---------------------------------------------

CF_BITMAP, CF_DIB, CF_HDROP, CF_DIBV5 = 2, 8, 15, 17
SECRET_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing",)  # KeePass, KeePassXC, 1Password…
_STANDARD_NAMES = {1: "CF_TEXT", 2: "CF_BITMAP", 7: "CF_OEMTEXT", 8: "CF_DIB", 13: "CF_UNICODETEXT",
                   15: "CF_HDROP", 16: "CF_LOCALE", 17: "CF_DIBV5"}  # fmt: skip


def _open_any(u) -> None:
    for _ in range(50):  # another program may have it open for a moment
        if u.OpenClipboard(None):
            return
        threading.Event().wait(0.02)
    raise PlatformError("presse-papiers occupé par un autre programme")


def _format_name(u, fmt: int) -> str:
    if fmt in _STANDARD_NAMES:
        return _STANDARD_NAMES[fmt]
    buffer = ctypes.create_unicode_buffer(256)
    u.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    return buffer.value if u.GetClipboardFormatNameW(fmt, buffer, 256) else f"format {fmt}"


def read_clipboard() -> tuple[str, str, list[str], list[str]]:
    """(kind, text, files, format names): kind « empty », « secret » (marked by a password
    manager: never read), « files », « text », « image » or « other »."""
    u, k = _dlls()
    shell32 = ctypes.WinDLL("shell32")
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    _open_any(u)
    try:
        formats, fmt = [], 0
        while fmt := u.EnumClipboardFormats(fmt):
            formats.append(fmt)
        names = [_format_name(u, f) for f in formats]
        if not formats:
            return "empty", "", [], []
        if any(n in SECRET_FORMATS for n in names):
            return "secret", "", [], names
        if CF_HDROP in formats and (drop := u.GetClipboardData(CF_HDROP)):
            count = shell32.DragQueryFileW(drop, 0xFFFFFFFF, None, 0)
            files = []
            for i in range(count):
                buffer = ctypes.create_unicode_buffer(shell32.DragQueryFileW(drop, i, None, 0) + 1)
                shell32.DragQueryFileW(drop, i, buffer, len(buffer))
                files.append(buffer.value)
            if files:
                return "files", "", files, names
        if CF_UNICODETEXT in formats and (handle := u.GetClipboardData(CF_UNICODETEXT)):
            pointer = k.GlobalLock(handle)
            try:
                text = ctypes.wstring_at(pointer) if pointer else ""
            finally:
                k.GlobalUnlock(handle)
            return ("text", text, [], names) if text.strip() else ("empty", "", [], names)
        if {CF_BITMAP, CF_DIB, CF_DIBV5} & set(formats):
            return "image", "", [], names
        return "other", "", [], names
    finally:
        u.CloseClipboard()


def copy_text(text: str) -> None:
    """Put text in the clipboard, as a copy in any program does (kept in the history)."""
    _put(CF_UNICODETEXT, text.encode("utf-16-le") + b"\0\0")


def drop_files(paths: list[str]) -> bytes:
    """A list of files as the clipboard holds it (CF_HDROP): a DROPFILES header (where the names
    start, a point, « in the window's frame », « Unicode names »), then the names, each ended by
    a null, the list by another."""
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    return header + "".join(p + "\0" for p in paths).encode("utf-16-le") + b"\0\0"


def copy_files(paths: list[str]) -> None:
    """Put files in the clipboard, as the Explorer's « Copier » does."""
    _put(CF_HDROP, drop_files(paths))


def clear() -> None:
    u, _ = _dlls()
    _open_any(u)
    try:
        u.EmptyClipboard()
    finally:
        u.CloseClipboard()


def _put(fmt: int, data: bytes) -> None:
    u, k = _dlls()
    _open_any(u)
    try:
        u.EmptyClipboard()
        handle = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise PlatformError("mémoire refusée pour le presse-papiers")
        pointer = k.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        k.GlobalUnlock(handle)
        if not u.SetClipboardData(fmt, handle):
            k.GlobalFree(handle)
            raise PlatformError(f"presse-papiers refusé (erreur {ctypes.get_last_error()})")
    finally:
        u.CloseClipboard()
