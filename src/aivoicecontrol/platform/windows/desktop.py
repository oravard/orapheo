"""Windows on Windows, as the Wayland side gives them (desktop/wayland.py ``Window``): the
handle as identifier, the title, and the program (the executable's name, « notepad »)."""

from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes

from aivoicecontrol.desktop.wayland import ACTIVATED, MINIMIZED, Window

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
DWMWA_CLOAKED = 14  # a Store app's window kept while it is closed or suspended: not shown
# The desktop and the taskbar: no window in front
log = logging.getLogger(__name__)

_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
# Store apps are drawn inside a frame of this program: the app is its child window
_FRAME_HOST = "applicationframehost"

_dlls_cache = None


def _dlls():
    global _dlls_cache
    if _dlls_cache is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc, wintypes.LPARAM]
        u.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetWindow.restype = wintypes.HWND
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = wintypes.LONG
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        _dlls_cache = u, k, enum_proc
    return _dlls_cache


def _text(u, hwnd) -> str:
    buffer = ctypes.create_unicode_buffer(u.GetWindowTextLengthW(hwnd) + 1)
    u.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def _class(u, hwnd) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def _pid(u, hwnd) -> int:
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def program_of(pid: int) -> str:
    """The executable's name without « .exe », in lower case; « » when not readable."""
    _, k, _ = _dlls()
    handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.splitext(os.path.basename(buffer.value))[0].lower()
    finally:
        k.CloseHandle(handle)


def _program(u, enum_proc, hwnd) -> str:
    pid = _pid(u, hwnd)
    program = program_of(pid)
    if program == _FRAME_HOST:
        inner: list[int] = []

        def child(handle, _param):
            if (other := _pid(u, handle)) != pid:
                inner.append(other)
                return False
            return True

        u.EnumChildWindows(hwnd, enum_proc(child), 0)
        if inner:
            program = program_of(inner[0]) or program
    return program


def front_window() -> Window | None:
    """The window in front, None for the desktop or the taskbar."""
    u, _, enum_proc = _dlls()
    hwnd = u.GetForegroundWindow()
    if not hwnd or _class(u, hwnd) in _SHELL_CLASSES:
        return None
    return Window(id=str(hwnd), title=_text(u, hwnd), app_id=_program(u, enum_proc, hwnd), states={ACTIVATED})


def _cloaked(hwnd) -> bool:
    cloaked = wintypes.DWORD()
    try:
        dwm = ctypes.WinDLL("dwmapi")
    except OSError:
        return False
    dwm.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
    )
    return bool(cloaked.value)


def list_windows() -> list[Window]:
    """The windows of the taskbar (shown, titled, not owned by another, no tool windows), the
    one in front first, then from the top of the screen down."""
    u, _, enum_proc = _dlls()
    front = u.GetForegroundWindow()
    handles: list[int] = []

    def visit(hwnd, _param):
        if (
            u.IsWindowVisible(hwnd)
            and u.GetWindowTextLengthW(hwnd)
            and not u.GetWindow(hwnd, GW_OWNER)
            and not u.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW
            and _class(u, hwnd) not in _SHELL_CLASSES
            and not _cloaked(hwnd)
        ):
            handles.append(hwnd)
        return True

    u.EnumWindows(enum_proc(visit), 0)
    windows = []
    for hwnd in handles:
        states = {ACTIVATED} if hwnd == front else set()
        if u.IsIconic(hwnd):
            states.add(MINIMIZED)
        windows.append(
            Window(id=str(hwnd), title=_text(u, hwnd), app_id=_program(u, enum_proc, hwnd), states=states)
        )
    return sorted(windows, key=lambda w: not w.active)


SW_RESTORE = 9


def activate(window_id: str) -> None:
    """Bring a window to the front, out of minimization. Windows lets only the program in front
    give the front away: the assistant's input thread is joined to the one in front for the
    time of the call (the usual way), then a harmless key (F24, on no keyboard) makes it the
    last one to have sent input, which Windows also accepts. Raises OSError when it stays behind."""
    u, k, _ = _dlls()
    hwnd = wintypes.HWND(int(window_id))
    for name, args in (("IsWindow", [wintypes.HWND]), ("SetForegroundWindow", [wintypes.HWND]),
                       ("BringWindowToTop", [wintypes.HWND]), ("ShowWindow", [wintypes.HWND, ctypes.c_int]),
                       ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL])):  # fmt: skip
        getattr(u, name).argtypes = args
    if not u.IsWindow(hwnd):
        raise OSError("cette fenêtre est fermée")
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, SW_RESTORE)
    if _front_is(u, hwnd):
        return
    u.SetForegroundWindow(hwnd)
    if _front_is(u, hwnd):
        return
    front_thread = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
    own_thread = k.GetCurrentThreadId()
    attached = front_thread not in (0, own_thread) and u.AttachThreadInput(own_thread, front_thread, True)
    try:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
    finally:
        if attached:
            u.AttachThreadInput(own_thread, front_thread, False)
    if _front_is(u, hwnd):
        return
    from aivoicecontrol.platform.windows.sendinput import KEYEVENTF_KEYUP, _send_input

    _send_input([(VK_F24, 0, 0), (VK_F24, 0, KEYEVENTF_KEYUP)])
    u.SetForegroundWindow(hwnd)
    if _front_is(u, hwnd):
        return
    try:  # UI Automation may give the focus where the program itself may not
        from aivoicecontrol.desktop.uia import focus_window

        focus_window(int(window_id))
    except Exception as exc:
        log.debug("Focus through UI Automation refused: %s", exc)
    if _front_is(u, hwnd):
        return
    u.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    u.SwitchToThisWindow(hwnd, True)  # as Alt+Tab does
    if not _front_is(u, hwnd):
        raise OSError("Windows garde une autre fenêtre au premier plan")


VK_F24 = 0x87


def _front_is(u, hwnd) -> bool:
    for _ in range(10):  # the change takes effect within a few milliseconds
        if u.GetForegroundWindow() == hwnd.value:
            return True
        time.sleep(0.02)
    return False
