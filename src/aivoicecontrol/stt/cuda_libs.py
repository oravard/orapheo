"""Make pip-installed NVIDIA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12) loadable.

CTranslate2 looks for libcublas / libcudnn through the dynamic loader, which does
not search inside site-packages. Preloading them with RTLD_GLOBAL registers their
sonames in the process, so later lookups by name succeed without LD_LIBRARY_PATH.

Windows: the packages put their DLLs in ``nvidia/<name>/bin``. CTranslate2 loads cuBLAS by
its name alone, with the loader's plain search order (not the folders added by
``os.add_dll_directory``): cuBLAS is loaded first by its full path, and a DLL already loaded
is found by its name. The folders also go into the DLL search (``os.add_dll_directory``) and
into PATH, for any library loaded later by name. CTranslate2 brings its own cudnn64_9.dll,
and Whisper needs none of cuDNN's other parts (nvidia-cudnn-cu12 is not installed there).
"""

from __future__ import annotations

import ctypes
import importlib.util
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

# Not needed by CTranslate2, and harmful when loaded globally: NVBLAS takes over the standard
# BLAS functions of the whole process (PyTorch's matrix products, for the speech synthesis,
# then fail with « [NVBLAS] CPU Blas library need to be provided »).
SKIPPED = ("libnvblas",)

# What CTranslate2 (CUDA 12 build) needs on top of the driver's libcuda. A GPU with its driver
# but without these (installed without the cuda option) is seen by CTranslate2, which then
# fails at the first transcription.
REQUIRED = ("libcublas.so.12", "libcudnn.so.9")
# Windows: loaded ahead by their full path, in this order (cuBLAS needs cuBLASLt)
WINDOWS_PRELOADED = ("cublasLt64_12.dll", "cublas64_12.dll")
WINDOWS_REQUIRED = ("cublas64_12.dll",)

_dll_dirs: list[object] = []  # Windows: os.add_dll_directory handles, kept for the whole run


def _nvidia_dirs(sub: str) -> list[Path]:
    """``nvidia/*/<sub>`` folders of the installed NVIDIA packages."""
    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return []
    return [d for base in spec.submodule_search_locations for d in sorted(Path(base).glob(f"*/{sub}"))]


def _nvidia_lib_files() -> list[Path]:
    files: list[Path] = []
    for lib_dir in _nvidia_dirs("lib"):
        files += sorted(p for p in lib_dir.glob("lib*.so*") if not p.name.startswith(SKIPPED))
    return files


def _preload_windows() -> list[str]:
    dirs = _nvidia_dirs("bin")
    if not _dll_dirs:  # once
        for folder in dirs:
            _dll_dirs.append(os.add_dll_directory(str(folder)))
        path = os.environ.get("PATH", "")
        os.environ["PATH"] = os.pathsep.join([*(str(d) for d in dirs), path] if path else map(str, dirs))
    loaded = []
    for name in WINDOWS_PRELOADED:
        for folder in dirs:
            if (folder / name).is_file():
                try:
                    ctypes.WinDLL(str(folder / name))
                    loaded.append(name)
                except OSError as exc:
                    log.debug("Could not preload %s: %s", folder / name, exc)
                break
    return loaded


def preload_nvidia_libs() -> list[str]:
    """Preload NVIDIA shared libraries shipped as pip packages. Returns the loaded file names.

    Libraries depend on each other; loading is retried until no further progress is made,
    so the order of discovery does not matter.
    """
    if sys.platform == "win32":
        return _preload_windows()
    if not sys.platform.startswith("linux"):
        return []
    pending = _nvidia_lib_files()
    loaded: list[str] = []
    while pending:
        failed = []
        for path in pending:
            try:
                ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)
                loaded.append(path.name)
            except OSError:
                failed.append(path)
        if len(failed) == len(pending):
            for path in failed:
                log.debug("Could not preload %s", path)
            break
        pending = failed
    return loaded


def missing_cuda_libs() -> list[str]:
    """The libraries of :data:`REQUIRED` that cannot be loaded (call after the preload)."""
    missing = []
    for name in WINDOWS_REQUIRED if sys.platform == "win32" else REQUIRED:
        try:
            ctypes.CDLL(name)
        except OSError:
            missing.append(name)
    return missing
