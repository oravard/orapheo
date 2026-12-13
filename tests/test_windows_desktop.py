"""Desktop tools on Windows: the clipboard read and written for the model (the tests' session
has its own clipboard, not the user's)."""

import os

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows clipboard")


def test_clipboard_copied_then_read_by_the_tools():
    from aivoicecontrol.mcp_servers import desktop

    assert (
        desktop.copy_to_clipboard("l’été « 2026 »") == "Texte copié dans le presse-papiers (14 caractères)."
    )
    assert desktop.get_clipboard() == "Texte du presse-papiers :\nl’été « 2026 »"
    assert desktop._primary() is None  # no primary selection on Windows


def test_password_marked_by_its_manager_is_never_read():
    from aivoicecontrol.desktop import clipboard
    from aivoicecontrol.platform.windows.clipboard import CF_UNICODETEXT, WindowsClipboard, _dlls

    board = WindowsClipboard()
    board.restore([(CF_UNICODETEXT, "motdepasse".encode("utf-16-le") + b"\0\0")])
    u, _ = _dlls()
    marker = u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
    assert u.OpenClipboard(board._hwnd)
    try:
        board._set(marker, b"\0")
    finally:
        u.CloseClipboard()
    assert clipboard.read().kind == "secret"


def test_copied_files_are_given_by_their_paths(tmp_path):
    import subprocess

    from aivoicecontrol.desktop import clipboard

    a, b = tmp_path / "a.txt", tmp_path / "b é.txt"
    a.write_text("a")
    b.write_text("b")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$c = New-Object System.Collections.Specialized.StringCollection; "
        f"$c.Add('{a}') | Out-Null; $c.Add('{b}') | Out-Null; "
        "[System.Windows.Forms.Clipboard]::SetFileDropList($c)"
    )
    subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], check=True)
    content = clipboard.read()
    assert content.kind == "files" and content.files == [str(a), str(b)]
