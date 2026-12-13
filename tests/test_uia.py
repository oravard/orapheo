"""Windows through UI Automation (desktop/uia.py): the text offsets, and on Windows native
windows of the test's own (a message box, a field), read and acted on with the AT-SPI names the
tools expect. Those need a desktop one sees: skipped over ssh (session 0); run them in the
user's session (the VM's « AIVC-sonde » task)."""

import asyncio
import os
import threading

import pytest

from aivoicecontrol.desktop import uia


def test_line_breaks_and_offsets():
    raw = "un\r\ndeux\rtrois"  # a Win32 field writes « \r\n », Notepad « \r »
    assert uia._plain(raw) == "un\ndeux\ntrois"
    plain = uia._plain(raw)
    for index in (0, 2, 3, 7, 8, len(plain)):
        assert uia._plain(raw[: uia._raw_offset(raw, index)]) == plain[:index]
    assert uia._line_breaks("a\nb", "x\r\ny") == "a\r\nb" and uia._line_breaks("a\nb", "x\ry") == "a\rb"
    assert uia._line_breaks("a\nb", "xy") == "a\nb"


def test_a_chromium_page_read_again_until_it_is_published(monkeypatch):
    """Chrome on Windows, not read for a while: its first tree has the toolbars but no page."""
    frame = uia.Node(("hwnd", "7"), role="frame", children=[uia.Node(("uia", "a"), role="tool bar")])
    page = uia.Node(("hwnd", "7"), role="frame", children=[uia.Node(("uia", "b"), role="document web")])
    reads = iter([frame, frame, page])
    reader = uia._Uia()
    monkeypatch.setattr(reader, "_read", lambda ref, max_nodes: next(reads))
    monkeypatch.setattr(uia, "_page_area", lambda hwnd: hwnd == 7)
    monkeypatch.setattr(uia.time, "sleep", lambda s: None)
    assert reader.tree(("hwnd", "7"), 100) is page

    reads = iter([frame])  # another program: read once
    monkeypatch.setattr(uia, "_page_area", lambda hwnd: False)
    assert reader.tree(("hwnd", "7"), 100) is frame

    reads = iter([frame] * (uia.PAGE_TRIES + 1))  # the page never comes: the frame, in the end
    monkeypatch.setattr(uia, "_page_area", lambda hwnd: True)
    assert reader.tree(("hwnd", "7"), 100) is frame


def _interactive() -> bool:
    """A desktop one sees (not session 0, where ssh runs: windows publish their frame only)."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    session = wintypes.DWORD()
    ctypes.WinDLL("kernel32").ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    return session.value != 0


interactive = pytest.mark.skipif(not _interactive(), reason="UI Automation on a desktop one sees")


def _native(make):
    """A native window made on a thread of its own, its messages handled there: (hwnd, result)."""
    ready, state = threading.Event(), {}

    def run():
        state["result"] = make(state, ready)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    if not ready.wait(10) or not state.get("hwnd"):
        pytest.skip("no native window")
    return state, thread


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


@interactive
def test_a_message_box_read_and_its_button_clicked():
    import ctypes
    import time

    u = ctypes.WinDLL("user32")
    u.FindWindowW.restype = ctypes.c_void_p

    def make(state, ready):
        def find():
            for _ in range(100):
                if hwnd := u.FindWindowW(None, "Essai UIA"):
                    state["hwnd"] = hwnd
                    ready.set()
                    return
                time.sleep(0.05)

        threading.Thread(target=find, daemon=True).start()
        return u.MessageBoxW(None, "Enregistrer les changements ?", "Essai UIA", 1)  # OK, Annuler

    state, thread = _native(make)

    async def main():
        async with uia.Accessibility() as a11y:
            root = await a11y.tree(("hwnd", str(state["hwnd"])))
            nodes = list(_walk(root))
            assert root.role == "frame" and root.name == "Essai UIA"
            assert any(n.role == "label" and "Enregistrer les changements" in n.name for n in nodes)
            again = {n.ref for n in _walk(await a11y.tree(("hwnd", str(state["hwnd"]))))}
            assert again == {n.ref for n in nodes}  # the same elements, the same numbers
            ok = next(n for n in nodes if n.role == "push button" and n.name == "OK")
            assert ok.actions[0] == "click" and await a11y.do_action(ok.ref, 0)

    asyncio.run(main())
    thread.join(5)
    assert state["result"] == 1  # IDOK: the button was pressed


@interactive
def test_a_field_read_and_changed():
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32")
    u.CreateWindowExW.restype = wintypes.HWND
    handle, text, size = wintypes.HWND, wintypes.LPCWSTR, ctypes.c_int
    u.CreateWindowExW.argtypes = [wintypes.DWORD, text, text, wintypes.DWORD, size, size, size, size,
                                  handle, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]  # fmt: skip
    u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    WS_OVERLAPPEDWINDOW, WS_VISIBLE, WS_CHILD, ES_MULTILINE = 0x00CF0000, 0x10000000, 0x40000000, 0x0004

    def make(state, ready):
        frame = u.CreateWindowExW(0, "STATIC", "Essai champ", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                  0, 0, 320, 240, None, None, None, None)  # fmt: skip
        style = WS_CHILD | WS_VISIBLE | ES_MULTILINE  # in a window, as in an application
        state["hwnd"] = u.CreateWindowExW(0, "EDIT", "un\r\ndeux trois", style, 0, 0, 300, 200,
                                          frame, None, None, None)  # fmt: skip
        state["frame"] = frame
        ready.set()
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))

    state, thread = _native(make)

    async def main():
        ref = ("hwnd", str(state["hwnd"]))
        async with uia.Accessibility() as a11y:
            field = await a11y.element(ref)
            assert field.role == "entry" and field.text == "un\ndeux trois"  # « \r\n » read as « \n »
            assert uia.EDITABLE_TEXT in field.interfaces
            assert await a11y.insert_text(ref, 7, " et")  # offsets in the text as read
            assert (await a11y.element(ref)).text == "un\ndeux et trois"
            # a classic field offers no text pattern: no selection there, refused cleanly (the
            # selection itself was checked live in Notepad)
            assert await a11y.select_text(ref, 4, 3) is False and await a11y.selection(ref) is None
            assert await a11y.delete_text(ref, 0, 3) and (await a11y.element(ref)).text == "deux et trois"

    try:
        asyncio.run(main())
    finally:
        u.PostMessageW(wintypes.HWND(state["frame"]), 0x0010, 0, 0)  # WM_CLOSE
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW(thread.native_id, 0x0012, 0, 0)  # WM_QUIT
        thread.join(5)
