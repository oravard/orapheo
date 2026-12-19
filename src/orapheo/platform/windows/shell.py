"""Windows shell: the user's usual folders (Known Folders, wherever OneDrive moved them),
hidden files (an attribute, not a leading dot) and the Recycle Bin."""

from __future__ import annotations

import ctypes
import os
import stat
import uuid
from ctypes import wintypes
from pathlib import Path

# XDG key (as in userdirs.ALIASES) -> Known Folder id
KNOWN_FOLDERS = {
    "DESKTOP": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "DOCUMENTS": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "DOWNLOAD": "374DE290-123F-4565-9164-39C4925E467B",
    "MUSIC": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "PICTURES": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "VIDEOS": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}
HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


class _Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> _Guid:
        guid = cls()
        ctypes.memmove(guid.bytes, uuid.UUID(text).bytes_le, 16)
        return guid


def known_folder(folder_id: str) -> Path | None:
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(_Guid),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    path = ctypes.c_wchar_p()
    guid = _Guid.of(folder_id)
    if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) != 0:
        return None
    try:
        return Path(path.value) if path.value else None
    finally:
        ole32.CoTaskMemFree(path)


def usual_folders(home: Path) -> dict[str, str]:
    """XDG key -> folder relative to the home folder (« OneDrive/Documents » when OneDrive
    keeps it), existing ones inside the home folder only."""
    found: dict[str, str] = {}
    for key, folder_id in KNOWN_FOLDERS.items():
        path = known_folder(folder_id)
        if path is None or not path.is_dir():
            continue
        try:
            rel = path.relative_to(home).as_posix()
        except ValueError:  # moved to another drive: not offered by name
            continue
        if rel != "." and rel not in found.values():
            found[key] = rel
    return found


def is_hidden(path: str | os.PathLike, attributes: int | None = None) -> bool:
    """Hidden or system file (AppData, « Application Data »…); ``attributes`` when already known
    (``DirEntry.stat().st_file_attributes``, read without another system call)."""
    if attributes is None:
        try:
            attributes = os.lstat(path).st_file_attributes  # type: ignore[attr-defined]
        except OSError:
            return False
    return bool(attributes & HIDDEN)


class _FileOp(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


FO_DELETE = 3
FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x4, 0x10, 0x40, 0x400
FOF_WANTNUKEWARNING = 0x4000  # too big for the Recycle Bin (or a network drive): Windows asks


def recycle(path: Path) -> None:
    """Put a file or folder in the Recycle Bin (restorable from it), without any dialog; one
    that cannot go there would be destroyed: Windows asks the user first."""
    shell32 = ctypes.WinDLL("shell32")
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_FileOp)]
    operation = _FileOp(
        wFunc=FO_DELETE,
        pFrom=str(path) + "\0",  # a list ending with an empty name
        fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_WANTNUKEWARNING | FOF_SILENT | FOF_NOERRORUI,
    )
    code = shell32.SHFileOperationW(ctypes.byref(operation))
    if code or operation.fAnyOperationsAborted:
        raise OSError(f"mise à la corbeille refusée ou annulée (code {code:#x})")
