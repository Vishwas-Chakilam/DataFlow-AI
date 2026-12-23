"""The boundary between orchestration and data code.

Each job is a plain function `run(ctx: JobContext) -> JobResult`. It runs in a separate
resource-limited process that has input files, parameters and an output directory, and no
credentials, database or network client.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contracts import Budget, DataContract, FileFormat, Limits, Policy, PredictionContract


@dataclass(frozen=True)
class JobContext:
    node_id: str
    inputs: dict[str, list[Path]]  # port name -> files, in edge order
    params: dict[str, Any]  # validated against the node's parameter model
    out_dir: Path
    data_contract: DataContract
    prediction_contract: PredictionContract | None
    policy: Policy
    budget: Budget
    limits: Limits
    file_format: FileFormat = FileFormat.CSV
    context: dict[str, Any] = field(default_factory=dict)
    progress: Callable[[float, str], None] = lambda _fraction, _code: None

    def input(self, port: str) -> Path:
        return self.inputs[port][0]


JobFunction = Callable[[JobContext], Any]
