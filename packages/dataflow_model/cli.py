"""Shared by predict.py (model.pkl) and score.py (model.onnx): read a CSV, write the answers. Standard library only."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from .answers import header, rows, safe_text

CHUNK_ROWS = 20_000


class InputError(Exception):
    """A problem with the input file that the user can fix."""


def checked_bytes(folder: Path, name: str) -> bytes:
    """The file, provided it is exactly the one that was packaged."""
    body = (folder / name).read_bytes()
    known = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["files"][name]["sha256"]
    if hashlib.sha256(body).hexdigest() != known:
        raise InputError(f"{name} is not the file that was packaged. Do not open it. Download the model again.")
    return body


def read_chunks(path: Path, needed: list[str], size: int = CHUNK_ROWS) -> Iterator[tuple[int, dict[str, list[str | None]]]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            names = [name.strip() for name in next(reader, [])]
            if not names:
                raise InputError("The input file is empty.")
            missing = [name for name in needed if name not in names]
            if missing:
                raise InputError("The input is missing these columns: " + ", ".join(missing))
            repeated = [name for name in needed if names.count(name) > 1]
            if repeated:
                raise InputError("These columns appear more than once: " + ", ".join(repeated))
            index = {name: names.index(name) for name in needed}
            first, count = 1, 0
            columns: dict[str, list[str | None]] = {name: [] for name in needed}
            for row in reader:
                if not row:
                    continue
                if len(row) != len(names):
                    raise InputError(f"Row {first + count} has {len(row)} values; the header has {len(names)}.")
                for name, position in index.items():
                    columns[name].append(row[position])
                count += 1
                if count == size:
                    yield first, columns
                    first, count, columns = first + count, 0, {name: [] for name in needed}
            if count:
                yield first, columns
            elif first == 1:
                raise InputError("The input has a header but no rows.")
    except UnicodeDecodeError:
        raise InputError("The input must be saved as UTF-8 CSV.") from None
    except csv.Error:
        raise InputError("The input is not a readable CSV file.") from None
    except OSError:
        raise InputError("The input file could not be opened.") from None


def _lines(model: Any, source: Path | None, periods: int | None) -> Iterator[list[str]]:
    """The header, then one line per answer."""
    if model.spec["task"] == "forecast":
        columns = None if source is None else next(read_chunks(source, model.columns, 10**9))[1]
        try:
            found = model.rows_ahead(columns, periods)
        except ValueError as problem:
            raise InputError(str(problem)) from None
        yield list(found[0])
        for item in found:
            yield [f"{v:.9g}" if isinstance(v, float) else str(v) for v in item.values()]
        return
    assert source is not None
    chunks = read_chunks(source, model.columns)
    first, columns = next(chunks)  # report problems with the layout before writing anything
    yield header(model.spec["output"])
    while True:
        found, notes = model.answers(columns)
        yield from rows(found, notes, first)
        item = next(chunks, None)
        if item is None:
            return
        first, columns = item


def check(model: Any, folder: Path) -> tuple[bool, str]:
    """Answer the shipped example and compare with the expected answers."""
    with (folder / "expected_output.csv").open(newline="", encoding="utf-8") as handle:
        expected = list(csv.reader(handle))[1:]
    actual = list(_lines(model, folder / "example_input.csv", None))[1:]
    if len(actual) != len(expected):
        return False, "Check failed: the number of rows differs."
    tolerance = json.loads((folder / "feature_spec.json").read_text(encoding="utf-8"))["tolerance"]
    difference = max(abs(float(a[1]) - float(e[1])) for a, e in zip(actual, expected, strict=True))
    if not difference <= tolerance:
        return False, f"Check failed: answers differ by up to {difference:.3g}; the limit is {tolerance:.3g}."
    if model.spec["task"] != "forecast" and any(a[2:-1] != e[2:] for a, e in zip(actual, expected, strict=True)):
        return False, "Check failed: decisions differ."
    return True, f"Check passed: {len(actual)} rows match within {tolerance:.3g}."


def main(load: Callable[[Path], Any], about: str, argv: list[str] | None = None) -> int:
    folder = Path(sys.argv[0]).resolve().parent
    parser = argparse.ArgumentParser(description=about)
    parser.add_argument("input", nargs="?", type=Path, help="CSV file with your original column names")
    parser.add_argument("-o", "--output", type=Path, default=Path("predictions.csv"))
    parser.add_argument("--periods", type=int, help="forecasts only: how far ahead to look")
    parser.add_argument("--check", action="store_true", help="compare the shipped example with its expected answers")
    args = parser.parse_args(argv)
    try:
        model = load(folder)
        if args.check:
            passed, message = check(model, folder)
            print(message)
            return 0 if passed else 1
        if args.input is None and model.spec["task"] != "forecast":
            parser.error("give an input CSV, or use --check")
        if args.input is not None and args.output.resolve() == args.input.resolve():
            raise InputError("Choose an output file that is different from the input.")
        lines, total = _lines(model, args.input, args.periods), -1
        first = next(lines)
        with args.output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow([safe_text(v) for v in first])
            for total, line in enumerate(lines):  # noqa: B007
                writer.writerow(line)
    except InputError as problem:
        print(problem, file=sys.stderr)
        return 2
    print(f"Wrote {total + 1} rows to {args.output}.")
    return 0
