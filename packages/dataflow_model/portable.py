"""Runs `model.onnx`, which holds no code. Needs numpy and onnxruntime only."""

from __future__ import annotations

import os
import sys
from typing import Any

import numpy as np

from .answers import answers
from .features import build_inputs, parse_fields, row_notes
from .forecast import ahead_of


def _current_cpp_runtime() -> bool:
    """On Windows, onnxruntime crashes without a message when the Visual C++ runtime is older than 14.40."""
    if sys.platform != "win32":
        return True
    import ctypes

    try:
        library = ctypes.WinDLL("msvcp140.dll")
        path = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(library._handle), path, 1024)
        size = ctypes.windll.version.GetFileVersionInfoSizeW(path.value, None)
        block, info, length = ctypes.create_string_buffer(size), ctypes.c_void_p(), ctypes.c_uint()
        ctypes.windll.version.GetFileVersionInfoW(path.value, 0, size, block)
        ctypes.windll.version.VerQueryValueW(block, "\\", ctypes.byref(info), ctypes.byref(length))
        packed = ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32))[2]
        return (packed >> 16, packed & 0xFFFF) >= (14, 40)
    except (OSError, ValueError):
        return False


if not _current_cpp_runtime():
    raise SystemExit("Install the current Microsoft Visual C++ Redistributable (x64), then try again.")

os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read when the library loads; its official builds report usage to their maker otherwise
import onnxruntime as ort  # noqa: E402


class PortableModel:
    def __init__(self, spec: dict[str, Any], onnx: bytes | None):
        self.spec, self.output, self.session = spec, spec.get("output"), None
        self.columns = [c["name"] for c in spec["columns"]]
        if onnx is not None:
            options = ort.SessionOptions()
            options.intra_op_num_threads = options.inter_op_num_threads = 1
            options.log_severity_level = 3
            self.session = ort.InferenceSession(onnx, sess_options=options, providers=["CPUExecutionProvider"])
            self.input_names = [i.name for i in self.session.get_inputs()]

    def raw(self, inputs: dict[str, np.ndarray]) -> np.ndarray:
        assert self.session is not None and self.output is not None
        return self.session.run([self.output["onnx_output"]], {n: inputs[n] for n in self.input_names})[0]

    def answers(self, columns: dict[str, list[str | None]]) -> tuple[dict[str, np.ndarray], list[str]]:
        parsed = parse_fields(columns, self.spec)
        return answers(self.raw(build_inputs(parsed, self.spec)), self.output), row_notes(parsed, self.spec)

    def _step(self, inputs: np.ndarray) -> np.ndarray:
        assert self.session is not None
        return self.session.run([self.spec["onnx_output"]], {self.input_names[0]: inputs})[0]

    def rows_ahead(self, columns: dict[str, list[str | None]] | None = None, periods: int | None = None) -> list[dict[str, Any]]:
        """What comes after these records, or after the history the model was trained on."""
        return ahead_of(self.spec, columns, periods, self._step)
