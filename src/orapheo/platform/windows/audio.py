"""The sound volume of the default output on Windows, through Core Audio (COM interfaces called
with ctypes: no extra package)."""

from __future__ import annotations

import contextlib
import ctypes
import uuid
from ctypes import wintypes

CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAudioEndpointVolume = "5CDF2C82-841E-4546-9722-0CF74078229A"
PKEY_Device_FriendlyName = ("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)
CLSCTX_ALL = 0x17
E_RENDER, E_MULTIMEDIA = 0, 1
STGM_READ = 0
VT_LPWSTR = 31

HRESULT = ctypes.c_long


class GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> GUID:
        guid = cls()
        ctypes.memmove(guid.bytes, uuid.UUID(text).bytes_le, 16)
        return guid


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("value", ctypes.c_void_p),
                ("padding", ctypes.c_void_p)]  # fmt: skip


class AudioError(OSError):
    pass


def _method(obj: ctypes.c_void_p, index: int, *argtypes):
    """Method ``index`` of a COM object's table, bound to the object."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)
    function = prototype(table[index])

    def call(*args):
        hr = function(obj, *args)
        if hr < 0:
            raise AudioError(f"Core Audio : erreur {hr & 0xFFFFFFFF:#010x}")
        return hr

    return call


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(table[2])(obj)


@contextlib.contextmanager
def _com():
    ole32 = ctypes.WinDLL("ole32")
    hr = ole32.CoInitializeEx(None, 0)  # multithreaded; S_FALSE or another mode: already set up
    try:
        yield ole32
    finally:
        if hr in (0, 1):
            ole32.CoUninitialize()


@contextlib.contextmanager
def _endpoint():
    """The default output device and its volume control."""
    with _com() as ole32:
        enumerator, device, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(GUID.of(CLSID_MMDeviceEnumerator)), None, CLSCTX_ALL,
                ctypes.byref(GUID.of(IID_IMMDeviceEnumerator)), ctypes.byref(enumerator),
            )  # fmt: skip
            if hr < 0:
                raise AudioError(f"Core Audio indisponible : {hr & 0xFFFFFFFF:#010x}")
            get_default = _method(enumerator, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
            try:
                get_default(E_RENDER, E_MULTIMEDIA, ctypes.byref(device))
            except AudioError as exc:
                raise AudioError("aucune sortie son") from exc
            activate = _method(device, 3, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.c_void_p))  # fmt: skip
            activate(ctypes.byref(GUID.of(IID_IAudioEndpointVolume)), CLSCTX_ALL, None, ctypes.byref(volume))
            yield device, volume
        finally:
            for obj in (volume, device, enumerator):
                _release(obj)


def _name(device: ctypes.c_void_p) -> str:
    store = ctypes.c_void_p()
    try:
        _method(device, 4, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(STGM_READ, ctypes.byref(store))
        key = PROPERTYKEY(GUID.of(PKEY_Device_FriendlyName[0]), PKEY_Device_FriendlyName[1])
        value = PROPVARIANT()
        _method(store, 5, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(
            ctypes.byref(key), ctypes.byref(value)
        )
        name = ctypes.wstring_at(value.value) if value.vt == VT_LPWSTR and value.value else ""
        ctypes.WinDLL("ole32").PropVariantClear(ctypes.byref(value))
        return name
    except AudioError:
        return ""
    finally:
        _release(store)


def get_volume() -> tuple[int, bool, str]:
    """Volume in %, muted, name of the output."""
    with _endpoint() as (device, volume):
        level, muted = ctypes.c_float(), wintypes.BOOL()
        _method(volume, 9, ctypes.POINTER(ctypes.c_float))(ctypes.byref(level))
        _method(volume, 15, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(muted))
        return round(level.value * 100), bool(muted.value), _name(device)


def set_volume(percent: int | None = None, mute: bool | None = None) -> None:
    """Windows' volume stops at 100 %."""
    with _endpoint() as (_device, volume):
        if percent is not None:
            level = max(0.0, min(percent, 100) / 100)
            _method(volume, 7, ctypes.c_float, ctypes.c_void_p)(level, None)
        if mute is not None:
            _method(volume, 14, wintypes.BOOL, ctypes.c_void_p)(bool(mute), None)
