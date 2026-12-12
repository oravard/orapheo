"""Windows desktop integration: Start menu and startup shortcuts, icon, Visual C++ runtime.

Shortcuts (.lnk) are written by PowerShell's ``WScript.Shell`` object: always there, no
extra package. The runtime is checked on the DLL Windows actually loads (System32's
``msvcp140.dll``): onnxruntime (Silero) crashes at import with one older than 14.40.
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
from pathlib import Path

VC_RUNTIME_MIN = (14, 40)
VC_RUNTIME_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
VC_RUNTIME_FIX = f"Installer la dernière version du runtime Visual C++ (x64) : {VC_RUNTIME_URL}"
ICON_SIZES = (16, 24, 32, 48, 64, 256)


def start_menu_dir() -> Path:
    """The user's own Start menu programs (no administrator rights needed)."""
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def startup_dir() -> Path:
    """Programs started with the user's session."""
    return start_menu_dir() / "Startup"


def _quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"  # a PowerShell literal string


def _powershell(script: str) -> str:
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode:
        raise OSError(proc.stderr.strip() or f"PowerShell a échoué ({proc.returncode})")
    return proc.stdout


def write_shortcut(
    path: Path, target: Path, arguments: str, *, icon: Path, description: str, workdir: Path
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _powershell(
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_quote(path)}); "
        f"$s.TargetPath = {_quote(target)}; $s.Arguments = {_quote(arguments)}; "
        f"$s.IconLocation = {_quote(f'{icon},0')}; $s.Description = {_quote(description)}; "
        f"$s.WorkingDirectory = {_quote(workdir)}; $s.Save()"
    )


def read_shortcut(path: Path) -> tuple[str, str]:
    """Target and arguments of a shortcut."""
    out = _powershell(
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_quote(path)}); "
        "$s.TargetPath; $s.Arguments"
    )
    target, arguments = [*out.splitlines(), "", ""][:2]
    return target, arguments


def ico_bytes(pngs: dict[int, bytes]) -> bytes:
    """An .ico file holding one PNG image per size (Windows Vista and later read PNG entries)."""
    sizes = sorted(pngs)
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = len(head) + 16 * len(sizes)
    entries, data = b"", b""
    for size in sizes:
        png = pngs[size]
        side = 0 if size >= 256 else size  # 0 stands for 256
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return head + entries + data


def file_version(path: Path) -> tuple[int, int, int, int] | None:
    """The version written in a DLL or program, None if unreadable."""
    version = ctypes.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, buffer):
        return None
    info, length = ctypes.c_void_p(), ctypes.c_uint()
    if (
        not version.VerQueryValueW(buffer, "\\", ctypes.byref(info), ctypes.byref(length))
        or length.value < 52
    ):
        return None
    # VS_FIXEDFILEINFO: signature, struct version, then file version (most, least significant)
    ms, ls = struct.unpack_from("<II", ctypes.string_at(info.value, 16), 8)
    return ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF


def vc_runtime_version() -> tuple[int, int, int, int] | None:
    system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    return file_version(system / "msvcp140.dll")


def vc_runtime_problem(version: tuple[int, ...] | None = None) -> str | None:
    """Why the Visual C++ runtime does not do (see :data:`VC_RUNTIME_FIX`), None if it does."""
    version = version or vc_runtime_version()
    if version is None:
        return "runtime Visual C++ introuvable (msvcp140.dll)"
    if version[:2] < VC_RUNTIME_MIN:
        found = ".".join(str(n) for n in version)
        need = ".".join(str(n) for n in VC_RUNTIME_MIN)
        return f"runtime Visual C++ trop ancien ({found}, il faut {need} ou plus)"
    return None
