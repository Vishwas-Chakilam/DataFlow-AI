"""Use model.pkl on a CSV file. Runs offline.

    python predict.py input.csv -o predictions.csv
    python predict.py --check

Opening a pickle file runs code. Only open model files that you trust.
"""

import pickle
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dataflow_model.cli import checked_bytes, main  # noqa: E402


def load(folder: Path):
    return pickle.loads(checked_bytes(folder, "model.pkl"))  # noqa: S301 - the reader is told to open trusted files only


if __name__ == "__main__":
    sys.exit(main(load, "Use a model created by DataFlowAI on a CSV file."))
