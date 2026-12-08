"""Make pip-installed NVIDIA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12) loadable.

CTranslate2 looks for libcublas / libcudnn through the dynamic loader, which does
not search inside site-packages. Preloading them with RTLD_GLOBAL registers their
sonames in the process, so later lookups by name succeed without LD_LIBRARY_PATH.
"""

from __future__ import annotations

import ctypes
import importlib.util
import logging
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


def _nvidia_lib_files() -> list[Path]:
    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return []
    files: list[Path] = []
    for base in spec.submodule_search_locations:
        for lib_dir in sorted(Path(base).glob("*/lib")):
            files += sorted(p for p in lib_dir.glob("lib*.so*") if not p.name.startswith(SKIPPED))
    return files


def preload_nvidia_libs() -> list[str]:
    """Preload NVIDIA shared libraries shipped as pip packages. Returns the loaded file names.

    Libraries depend on each other; loading is retried until no further progress is made,
    so the order of discovery does not matter.
    """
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
    for name in REQUIRED:
        try:
            ctypes.CDLL(name)
        except OSError:
            missing.append(name)
    return missing
