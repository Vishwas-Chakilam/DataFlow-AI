"""Opens a finished download in a separate interpreter with networking disabled. Not shipped.

    python -I verify_runner.py --versions numpy onnxruntime
    python -I verify_runner.py pickle|onnx <download folder> <cases.json> <result.json>

This is the only place where DataFlowAI opens a pickle, and only one its own training job has just written.
Prints nothing from the data: a failure reports its exception type only.
"""

import json
import sys
from pathlib import Path


def _no_network(event: str, _args: tuple) -> None:
    # Reading this machine's own name sends nothing; platform.system() needs it on Windows.
    if event.startswith("socket.") and event != "socket.gethostname":
        raise RuntimeError("networking is disabled")


def _versions(names: list[str]) -> dict[str, str]:
    from importlib.metadata import version

    return {"python": ".".join(map(str, sys.version_info[:3])), **{n: version(n) for n in names}}


def _load_cpp_runtime() -> None:
    """Windows development only: prefer a newer C++ runtime over an old system copy."""
    import ctypes

    for library in (*(Path(sys.prefix, "Scripts", n) for n in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll")),
                    Path(sys.prefix, "Lib", "site-packages", "sklearn", ".libs", "msvcp140.dll")):
        if library.exists():
            ctypes.WinDLL(str(library))


def main(kind: str, folder: Path, cases_path: str, result_path: str) -> None:
    sys.path.insert(0, str(folder))
    import dataflow_model
    from dataflow_model import cli, fields

    if any(folder.resolve() not in Path(m.__file__).resolve().parents for m in (dataflow_model, fields)):
        raise RuntimeError("the download did not use its own code")
    script = "predict" if kind == "pickle" else "score"
    model = __import__(script).load(folder)
    results = {}
    for case in json.loads(Path(cases_path).read_text(encoding="utf-8")):
        results[case["name"]] = _answer(kind, model, case["columns"])
    passed, _ = cli.check(model, folder)
    extra = sorted(m for m in sys.modules if m.split(".")[0] in ("torch", "luna_domain", "luna_models"))
    if extra:
        raise RuntimeError("the download needs a package it does not list")
    Path(result_path).write_text(json.dumps({"cases": results, "check_passed": passed}), encoding="utf-8")


def _answer(kind: str, model: object, columns: dict | None) -> dict:
    if model.spec["task"] == "forecast":
        found = model.rows_ahead(columns)
        return {"numbers": [r["forecast"] for r in found], "labels": [r["period_start"] for r in found]}
    if kind == "pickle":  # the way the README shows it, from a pandas table
        import pandas as pd

        table = model.predict_table(pd.DataFrame(columns, dtype=object))
        named = [table[c] for c in table.columns if c != "notes"]
    else:
        named = list(model.answers(columns)[0].values())
    return {"numbers": named[0].tolist(), "labels": named[1].tolist() if len(named) > 1 else None}


if __name__ == "__main__":
    sys.addaudithook(_no_network)
    try:
        if sys.platform == "win32":
            _load_cpp_runtime()
        if sys.argv[1] == "--versions":
            print(json.dumps(_versions(sys.argv[2:])))
        else:
            main(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:5])
    except BaseException as problem:  # noqa: BLE001 - includes SystemExit, whose text could quote data
        print(type(problem).__name__, file=sys.stderr)
        sys.exit(3)
