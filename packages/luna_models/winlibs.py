"""Windows development only: load a current C++ runtime before PyTorch, onnxruntime or scikit-learn.

An old copy in the system folder makes them crash without a message. Does nothing elsewhere.
"""

import sys
from pathlib import Path


def prepare() -> None:
    if sys.platform != "win32":
        return
    import ctypes

    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll", "msvcp140.dll"):
        library = Path(sys.prefix) / "Scripts" / name  # from the development package msvc-runtime
        if library.exists():
            ctypes.WinDLL(str(library))
