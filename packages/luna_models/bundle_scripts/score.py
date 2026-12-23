"""Use model.onnx on a CSV file. It holds no code, and needs numpy and onnxruntime only. Runs offline.

    python score.py input.csv -o predictions.csv
    python score.py --check
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dataflow_model.cli import checked_bytes, main  # noqa: E402


def load(folder: Path):
    from dataflow_model.portable import PortableModel

    spec = json.loads((folder / "feature_spec.json").read_text(encoding="utf-8"))
    return PortableModel(spec, checked_bytes(folder, "model.onnx"))


if __name__ == "__main__":
    sys.exit(main(load, "Use a model created by DataFlowAI on a CSV file."))
