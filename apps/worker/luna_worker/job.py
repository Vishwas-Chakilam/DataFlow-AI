"""Child process entry point: `python -m luna_worker.job <job> <workdir> <cpu_seconds>`.

Holds no credentials. Writes result.json containing either a result or a safe coded error.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import sys
from pathlib import Path

from luna_domain.contracts import Budget, DataContract, FileFormat, Limits, Policy, PredictionContract
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext

JOBS = {
    "inspect": "luna_analysis.inspect", "profile": "luna_analysis.profile", "standardize": "luna_analysis.standardize",
    "deduplicate": "luna_analysis.deduplicate", "missing": "luna_analysis.missing", "explore": "luna_analysis.explore",
    "segment": "luna_analysis.segment", "publish": "luna_analysis.publish", "train": "luna_models.train",
    "export": "luna_models.export", "ideas": "luna_analysis.ideas", "query": "luna_analysis.query", "ask": "luna_analysis.ask",
}


def _limit(cpu_seconds: int, max_file_bytes: int) -> None:
    try:
        import resource
    except ImportError:  # Windows development only; containers always have it
        return
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds * 4, cpu_seconds * 4 + 5))
    resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (512, 512))


def _write(path: Path, body: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(body), encoding="utf-8")
    os.replace(temporary, path)


def _progress(path: Path, body: dict) -> None:
    with contextlib.suppress(PermissionError):  # on Windows the reader may hold the file; the next update replaces it
        _write(path, body)


def main() -> int:
    job, work, seconds = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
    try:
        spec = json.loads((work / "spec.json").read_text(encoding="utf-8"))
        limits = Limits.model_validate(spec["limits"])
        _limit(seconds, limits.max_expanded_bytes * 2)
        if job == "intake":
            from luna_analysis.intake import inspect_structure

            result = inspect_structure(work / spec["inputs"]["raw"][0], FileFormat(spec["file_format"]), limits)
        elif job.startswith("join_"):
            from luna_analysis import combine

            result = combine.run(job, work, spec, limits)
        else:
            contract = spec["prediction_contract"]
            ctx = JobContext(
                node_id=spec["node_id"],
                inputs={port: [work / name for name in names] for port, names in spec["inputs"].items()},
                params=spec["params"], out_dir=work / "out",
                data_contract=DataContract.model_validate(spec["data_contract"]),
                prediction_contract=PredictionContract.model_validate(contract) if contract else None,
                policy=Policy.model_validate(spec["policy"]), budget=Budget.model_validate(spec["budget"]),
                limits=limits, file_format=FileFormat(spec["file_format"]), context=spec["context"],
                progress=lambda fraction, code: _progress(work / "progress.json", {"fraction": fraction, "code": code}),
            )
            outcome = importlib.import_module(JOBS[job]).run(ctx)
            result = outcome if isinstance(outcome, dict) else outcome.model_dump(mode="json")
        _write(work / "result.json", {"result": result})
        return 0
    except LunaError as exc:
        _write(work / "result.json", {"error": {"code": exc.code, "message": exc.message}})
    except MemoryError:
        _write(work / "result.json", {"error": {"code": ErrorCode.RESOURCE_EXHAUSTED, "message": "This stage ran out of memory."}})
    except Exception as exc:  # the text may quote customer data, so only the type and location are kept
        frame = exc.__traceback__
        while frame and frame.tb_next:
            frame = frame.tb_next
        where = f"{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}" if frame else "?"
        _write(work / "result.json", {"error": {
            "code": ErrorCode.INTERNAL, "message": f"This stage hit an unexpected problem ({type(exc).__name__} at {where}).",
        }})
    return 1


if __name__ == "__main__":
    sys.exit(main())
