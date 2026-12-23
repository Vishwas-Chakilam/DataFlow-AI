"""Every accepted format gives the same table, and hostile or unsupported files are refused."""

from __future__ import annotations

import bz2
import csv
import gzip
import io
import json
import struct
import zipfile
import zlib
from datetime import date, datetime, time, timedelta
from pathlib import Path

import openpyxl
import polars as pl
import pytest
from backports import zstd

from luna_analysis.intake import inspect_structure
from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import RETRYABLE, ErrorCode, LunaError
from luna_domain.formats import FORMATS, format_of, refusal

SAMPLES = Path(__file__).parents[2] / "fixtures/formats"
SECRET = "SECRET-CELL"
BIG = 9_007_199_254_740_993
NAMES = ["code", "amount", "big", "day", "at", "ok", "note"]
ROWS = [
    [f"{i:03d}", f"{i * 7}.{i:02d}", str(BIG + i), f"2024-{1 + i % 12:02d}-{1 + i % 28:02d}", f"2024-03-{1 + i % 28:02d}T09:{i:02d}:30Z",
     "true" if i % 3 == 0 else "false", "" if i % 4 == 0 else f"Café {i}, open"]
    for i in range(1, 25)
]


def preview(path, kind, limits=None):
    return inspect_structure(path, FileFormat(kind), limits or Limits())


def fails(runner, path, kind, code) -> str:
    """Refused at upload and in the stage, with the same final code and no cell value."""
    messages = []
    for attempt in (lambda: preview(path, kind, runner.limits), lambda: runner.run("inspect", path, kind)):
        with pytest.raises(LunaError) as caught:
            attempt()
        assert caught.value.code == code, caught.value.message
        assert code not in RETRYABLE and SECRET not in str(caught.value) + json.dumps(caught.value.details)
        messages.append(caught.value.message)
    return messages[0]


def as_csv(delimiter=",") -> bytes:
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter, lineterminator="\n").writerows([NAMES, *ROWS])
    return out.getvalue().encode()


def as_records() -> list[dict]:
    typed = lambda r: r | {"amount": float(r["amount"]), "big": int(r["big"]), "ok": r["ok"] == "true", "note": r["note"] or None}  # noqa: E731
    return [typed(dict(zip(NAMES, row, strict=True))) for row in ROWS]


def as_xlsx(path: Path, rows=None, title=()) -> Path:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in title:
        sheet.append(row)
    if rows is None:
        rows = [NAMES] + [[r[0], float(r[1]), r[2], date.fromisoformat(r[3]), datetime.fromisoformat(r[4][:-1]), r[5] == "true", r[6] or None] for r in ROWS]
    for row in rows:
        sheet.append(row)
    book.save(path)
    return path


def zipped(path: Path, members: dict[str, bytes], method=zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", method) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def write(folder: Path, name: str) -> Path:
    path = folder / name
    makers = {
        "t.csv": as_csv, "t.tsv": lambda: as_csv("\t"), "t.txt": lambda: as_csv("|"),
        "t.json": lambda: json.dumps(as_records(), indent=1).encode(),
        "wrapped.json": lambda: json.dumps({"page": {"n": 1}, "ids": [1, 2], "data": as_records()}).encode(),
        "t.jsonl": lambda: "\n".join(map(json.dumps, as_records())).encode(),
        "t.csv.gz": lambda: gzip.compress(as_csv()), "t.csv.bz2": lambda: bz2.compress(as_csv()), "t.csv.zst": lambda: zstd.compress(as_csv()),
        "two-frames.csv.zst": lambda: zstd.compress(as_csv()[:500]) + zstd.compress(as_csv()[500:]),
        "t.jsonl.gz": lambda: gzip.compress("\n".join(map(json.dumps, as_records())).encode()),
    }
    if name in makers:
        path.write_bytes(makers[name]())
    elif name == "t.xlsx":
        as_xlsx(path)
    elif name == "t.zip":
        zipped(path, {"export/t.csv": as_csv(), "__MACOSX/export/._t.csv": b"x"})
    elif name == "workbook.zip":
        zipped(path, {"t.xlsx": as_xlsx(folder / "inner.xlsx").read_bytes()})
    elif name == "t.parquet":
        frame = pl.read_csv(as_csv(), infer_schema=False).with_columns(
            pl.col("amount").cast(pl.Decimal(12, 2)), pl.col("big").cast(pl.Int64), pl.col("day").str.to_date(), pl.col("ok") == "true",
            pl.col("at").str.to_datetime(time_zone="UTC"), pl.when(pl.col("note") != "").then("note"))
        frame.write_parquet(path)
    else:
        return SAMPLES / name
    return path


@pytest.mark.parametrize(("name", "kind", "facts"), [
    ("t.tsv", "csv", {"delimiter": "\t"}), ("t.txt", "csv", {"delimiter": "|"}), ("t.json", "json", {"format": "json"}),
    ("wrapped.json", "json", {"format": "json"}), ("t.jsonl", "jsonl", {"format": "jsonl"}), ("t.jsonl", "json", {"format": "jsonl"}),
    ("t.json", "jsonl", {"format": "json"}), ("t.csv.gz", "csv", {"compression": "gzip"}), ("t.csv.bz2", "csv", {"compression": "bzip2"}),
    ("t.csv.zst", "csv", {"compression": "zstd"}), ("two-frames.csv.zst", "csv", {"compression": "zstd"}), ("t.jsonl.gz", "jsonl", {"compression": "gzip"}),
    ("t.zip", "zip", {"format": "csv", "compression": "zip"}), ("workbook.zip", "zip", {"format": "xlsx", "sheet": "Data"}),
    ("t.xlsx", "xlsx", {"sheet": "Data", "other_sheets": [], "header_row": 1}), ("table.xls", "xls", {"sheet": "Data", "other_sheets": ["About"]}),
    ("t.parquet", "parquet", {"format": "parquet"}), ("table.feather", "arrow", {"format": "arrow"}), ("table.arrows", "arrow", {"format": "arrow"}),
    ("table.orc", "orc", {"format": "orc"}), ("table.avro", "avro", {"format": "avro"}),
])
def test_the_same_table_in_every_format(runner, tmp_path, name, kind, facts):
    expected = runner.chain(write(tmp_path, "t.csv"), "inspect", "standardize", "deduplicate")["deduplicate"].table
    path = write(tmp_path, name)
    found = preview(path, kind)
    assert found["columns"] == NAMES and found["row_estimate"] == len(ROWS) and facts.items() <= found.items()
    stages = runner.chain(path, "inspect", "standardize", "deduplicate", file_format=kind)
    assert stages["inspect"].result.rows.model_dump() == {"input": 24, "output": 24, "merged": 0, "quarantined": 0, "rejected": 0}
    values = [c for c in expected.columns if not c.endswith("__raw")]
    actual = stages["deduplicate"].table
    assert actual.columns == expected.columns and actual.select(values).equals(expected.select(values))
    assert actual["big"].to_list() == [r[2] for r in ROWS] and actual["code"][0] == "001"


# ---------------------------------------------------------------- names and types


def test_names_decide_the_declared_format():
    assert [format_of(n) for n in ("A.CSV", "a.tsv.gz", "a.b.json.zst", "a.zip", "a.feather")] == ["csv", "csv", "json", "zip", "arrow"]
    for name in ("a", "a.gz", "a.parquet.gz", "a.pdf", "a.docx", "a.png", "a.xlsm", "a.xlsb", "a.ods", "a.csv.gz.gz"):
        assert format_of(name) is None
    assert "macros" in refusal("a.xlsm") and "Documents" in refusal("a.docx") and "table.csv.gz" in refusal("a.gz")
    extensions = [e for info in FORMATS.values() for e in info.extensions]
    assert len(extensions) == len(set(extensions)) and all(format_of(f"x{e}") for e in extensions)


@pytest.mark.parametrize(("kind", "content", "code"), [
    ("csv", b"%PDF-1.7 " + SECRET.encode(), ErrorCode.UNSUPPORTED_FORMAT),
    ("csv", b"\x89PNG\r\n\x1a\n", ErrorCode.UNSUPPORTED_FORMAT),
    ("csv", b"<html><table>", ErrorCode.UNSUPPORTED_FORMAT),
    ("csv", b'[{"a": 1}]', ErrorCode.UNSUPPORTED_FORMAT),
    ("csv", b"PAR1xxxxPAR1", ErrorCode.UNSUPPORTED_FORMAT),
    ("xlsx", b"<html><table>", ErrorCode.UNSUPPORTED_FORMAT),
    ("xlsx", b"a,b\n1,2\n", ErrorCode.STRUCTURE_INVALID),
    ("xlsx", b"PK\x03\x04broken", ErrorCode.UNSUPPORTED_FORMAT),
    ("arrow", b"FEA1....", ErrorCode.UNSUPPORTED_FORMAT),
    ("arrow", b"ARROW1\0\0" + b"\xff" * 40, ErrorCode.STRUCTURE_INVALID),
    ("avro", b"Obj\x01" + b"\xff" * 40, ErrorCode.STRUCTURE_INVALID),
    ("orc", b"ORC" + b"\x01" * 40 + b"ORC\x05", ErrorCode.STRUCTURE_INVALID),
    ("xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600, ErrorCode.STRUCTURE_INVALID),
    ("csv", gzip.compress(b"a,b\n1,2\n" * 5000)[:-20], ErrorCode.STRUCTURE_INVALID),
    ("csv", gzip.compress(gzip.compress(b"a,b\n1,2\n")), ErrorCode.UNSUPPORTED_FORMAT),
    ("csv", gzip.compress(b"%PDF-1.7"), ErrorCode.UNSUPPORTED_FORMAT),
    ("json", b"", ErrorCode.EMPTY_FILE),
    ("json", b"[]", ErrorCode.EMPTY_FILE),
    ("json", b'{"a": 1}', ErrorCode.STRUCTURE_INVALID),
    ("json", b'[{"a": 1}, {"a": ', ErrorCode.STRUCTURE_INVALID),
    ("json", b'[{"a": 1},]', ErrorCode.STRUCTURE_INVALID),
    ("json", b'[{"a": 1}] x', ErrorCode.STRUCTURE_INVALID),
    ("json", b'{"a": [{"x": 1}], "b": [{"y": 1}]}', ErrorCode.UNSUPPORTED_FORMAT),
    ("json", b'[{"a": ' + b"[" * 200_000 + b"]" * 200_000 + b"}]", ErrorCode.STRUCTURE_INVALID),
])
def test_wrong_or_damaged_content(runner, csv_file, kind, content, code):
    fails(runner, csv_file(content, "upload"), kind, code)


def test_a_csv_may_start_like_another_format(runner, csv_file):
    assert preview(csv_file("ORCID,x\n1,2\n"), "csv")["columns"] == ["ORCID", "x"]


def test_damaged_binary_files_are_data_errors(runner, tmp_path):
    for name, kind in (("table.orc", "orc"), ("table.avro", "avro"), ("table.feather", "arrow"), ("table.arrows", "arrow"), ("table.xls", "xls")):
        content = (SAMPLES / name).read_bytes()
        for cut in (len(content) // 3, len(content) // 2, len(content) * 9 // 10):
            broken = bytearray(content)
            broken[cut : cut + 60] = b"\xff" * 60
            for number, data in enumerate((content[:cut], bytes(broken))):
                path = tmp_path / f"{cut}-{number}-{name}"
                path.write_bytes(data)
                try:
                    runner.run("inspect", path, kind)  # damage in a value can leave the file readable
                except LunaError as exc:
                    assert exc.code not in RETRYABLE, (name, cut, number, exc)


# ---------------------------------------------------------------- JSON, nesting and precision


def test_json_rejects_are_counted_by_record(runner, csv_file):
    items = ['{"id": 1, "x": {"a": {"b": 1.10}, "c": null}}', "7", '{"id": 2, "id": 3}', '{"x.c": 1, "x": {"c": 2}}'] + ['{"id": 9}'] * 100
    stage = runner.run("inspect", csv_file("[" + ",\n ".join(items) + "]", "a.json"), "json")
    assert stage.table.columns == ["id", "x.a", "x.c", "_luna_row"]
    assert stage.table.row(0) == ("1", '{"b":1.10}', "", 1) and stage.table["_luna_row"].to_list()[1] == 5
    with (stage.out / "rejects.csv").open(encoding="utf-8", newline="") as handle:
        assert [(r["line"], r["reason"]) for r in csv.DictReader(handle)] == [("2", "not_an_object"), ("3", "repeated_field"), ("4", "repeated_field")]


def test_json_records_split_across_read_blocks(runner, csv_file):
    records = [{"id": i, "text": "é\"]},{" * (i % 97)} for i in range(5000)]
    stage = runner.run("inspect", csv_file(json.dumps({"rows": records, "total": 5000}, ensure_ascii=False), "a.json"), "json")
    assert stage.table["text"].to_list() == [r["text"] for r in records]
    assert any("1 other top-level field was" in w for w in stage.result.warnings)


def test_nested_and_precise_values_in_typed_files(runner, tmp_path):
    path = tmp_path / "a.parquet"
    pl.DataFrame({
        "big": [2**63 - 1, None], "exact": pl.Series(["123456789012345678901234.5678", None]).cast(pl.Decimal(38, 4)),
        "at": pl.Series([1_700_000_000_123_456_789, None]).cast(pl.Datetime("ns")), "clock": [time(4, 5, 6), None],
        "where": [{"city": "Aville", "geo": {"lat": 1.5}}, None], "tags": [["a", None, 'q"'], None], "odd": [[float("nan"), 0.1], []],
    }).write_parquet(path)
    table = runner.run("inspect", path, "parquet").table
    assert table.columns[:-1] == ["big", "exact", "at", "clock", "where.city", "where.geo", "tags", "odd"]
    assert table.row(0)[:-1] == (
        "9223372036854775807", "123456789012345678901234.5678", "2023-11-14T22:13:20.123456789", "04:05:06", "Aville", '{"lat":1.5}',
        '["a",null,"q\\""]', "[nan,0.1]")
    assert table.row(1)[:-1] == ("",) * 7 + ("[]",)


def test_orc_keeps_nanoseconds_old_dates_and_nesting(runner):
    table = runner.run("inspect", SAMPLES / "nested.orc", "orc").table
    assert table.rows() == [("1", "Aville", "[1.5,2.0]", "2023-11-14T22:13:20.123456789", "0.1", "1890-05-06", 1), ("2", "", "", "", "", "1969-12-31", 2)]


# ---------------------------------------------------------------- workbooks


def test_workbook_values(runner, tmp_path):
    path = tmp_path / "a.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["n", "zip", "when", "span", "clock", "error", "total", "text"])
    sheet.append([1.1, 123, datetime(2024, 2, 29, 13, 5, 7, 250000), timedelta(hours=30, minutes=5), time(6, 7), "#N/A", "=A2*2", "line_x000D_\n_x0041__x0000_"])
    sheet.append([12345678901234567890, 7, date(1900, 1, 15), timedelta(0), time(0), "#DIV/0!", "=1", "x"])
    sheet.append([None] * 8)
    sheet.append([-1e-7, 8, date(1899, 12, 31), None, None, None, 5, " y "])
    sheet["B2"].number_format = "00000"
    sheet["A2"].number_format = '"day" 0.00 [Red]'
    sheet.merge_cells("H6:I6")
    book.save(path)
    stage = runner.run("inspect", path, "xlsx")
    assert stage.table.rows() == [
        ("1.1", "00123", "2024-02-29T13:05:07.250000", "30:05:00", "06:07:00", "#N/A", "", "line\r\nA_x0000_", 1),
        ("12345678901234570000", "7", "1900-01-15", "00:00:00", "00:00:00", "#DIV/0!", "", "x", 2),
        ("-0.0000001", "8", stage.table["when"][2], "", "", "", "5", " y ", 3),
    ]
    notes = " ".join(stage.result.warnings)
    assert "2 formula cells have no saved result" in notes and "1 merged area" in notes and "1 blank line skipped" in notes
    assert preview(path, "xlsx")["row_estimate"] == 3


def test_sheet_choice_and_title_rows_are_recorded(runner, tmp_path):
    path = tmp_path / "a.xlsx"
    book = openpyxl.Workbook()
    book.active.title = "Cover"
    book.active["A1"] = "Read me"
    hidden = book.create_sheet("Old")
    hidden.sheet_state = "hidden"
    data = book.create_sheet("Visits")
    later = book.create_sheet("Later")
    for sheet in (hidden, data, later):
        for row in (["Visits in May"], [], ["id", "site"], [1, "north"], [2, "south"]):
            sheet.append(row)
    book.save(path)
    found = preview(path, "xlsx")
    assert (found["sheet"], found["other_sheets"], found["header_row"]) == ("Visits", ["Cover", "Old", "Later"], 3)
    stage = runner.run("inspect", path, "xlsx")
    assert stage.table.rows() == [("1", "north", 1), ("2", "south", 2)]
    notes = " ".join(stage.result.warnings)
    assert "4 sheets" in notes and "Row 3 was used as the header" in notes and "Visits" not in notes


def test_a_cover_sheet_with_several_lines_is_not_the_table(runner, tmp_path):
    path = tmp_path / "a.xlsx"
    book = openpyxl.Workbook()
    for line in ("Read me", "Invented data", "=1+1"):
        book.active.append([line])
    book.create_sheet("Data")
    book.save(path)
    found = preview(path, "xlsx")  # no other table, so the single column is all there is
    assert (found["sheet"], found["row_estimate"]) == ("Sheet", 1) and any("1 formula cell" in w for w in found["warnings"])
    for row in (["id", "site"], [1, "north"]):
        book["Data"].append(row)
    book.save(path)
    found = preview(path, "xlsx")
    assert (found["sheet"], found["other_sheets"], found["columns"]) == ("Data", ["Sheet"], ["id", "site"])
    assert not any("formula" in w for w in found["warnings"])


def test_header_is_not_guessed(runner, tmp_path):
    path = as_xlsx(tmp_path / "a.xlsx", [["Report", "May"], ["id", "a", "b", "c", "d"], [1, 2, 3, 4, 5]])
    assert "Delete the rows above the header" in fails(runner, path, "xlsx", ErrorCode.STRUCTURE_INVALID)
    indexed = as_xlsx(tmp_path / "b.xlsx", [[None, "a"], [0, "x"], [1, "y"]])  # how pandas writes its index
    assert preview(indexed, "xlsx")["columns"] == ["column_1", "a"]
    fails(runner, as_xlsx(tmp_path / "c.xlsx", [["only"]]), "xlsx", ErrorCode.EMPTY_FILE)


def test_cells_outside_the_table_are_set_aside(runner, tmp_path):
    rows = [["a", "b"], *([i, i] for i in range(60)), [1, 2, SECRET]]
    stage = runner.run("inspect", as_xlsx(tmp_path / "a.xlsx", rows), "xlsx")
    assert stage.result.rows.model_dump() == {"input": 61, "output": 60, "merged": 0, "quarantined": 0, "rejected": 1}
    with (stage.out / "rejects.csv").open(encoding="utf-8", newline="") as handle:
        assert [(r["row"], r["line"], r["reason"]) for r in csv.DictReader(handle)] == [("61", "62", "wrong_width")]


def rebuilt(source: Path, target: Path, change) -> Path:
    """Copy a workbook with some of its parts replaced."""
    with zipfile.ZipFile(source) as archive:
        members = {n: archive.read(n) for n in archive.namelist()}
    return zipped(target, change(members) or members)


REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def test_a_workbook_as_excel_writes_it(runner, tmp_path):
    """Shared strings with formatting and pronunciation hints, prefixed names, cached results and the 1904 calendar."""
    def cells(row: int, *values: str) -> str:
        return f'<x:row r="{row}">' + "".join(v.replace("<x:c", f'<x:c r="{"ABCDEFG"[i]}{row}"', 1) for i, v in enumerate(values) if v) + "</x:row>"

    def shared(number: int) -> str:
        return f'<x:c t="s"><x:v>{number}</x:v></x:c>'

    strings = ["<t>city</t>", "<t>rate</t>", "<t>day</t>", "<t>sum</t>", "<t>flag</t>", "<t>label</t>", "<t>late</t>",
               '<r><t xml:space="preserve">New </t></r><r><rPr><b/></rPr><t>Aville</t></r><rPh sb="0" eb="1"><t>hint</t></rPh>']
    path = zipped(tmp_path / "a.xlsx", {
        "[Content_Types].xml": b"<Types/>",
        "_rels/.rels": f'<Relationships><Relationship Id="a" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'.encode(),
        "xl/workbook.xml": f'<x:workbook xmlns:x="m" xmlns:r="{REL}"><x:workbookPr date1904="1"/><x:sheets><x:sheet name="S" sheetId="1" r:id="b"/></x:sheets></x:workbook>'.encode(),
        "xl/_rels/workbook.xml.rels": (f'<Relationships><Relationship Id="b" Type="{REL}/worksheet" Target="worksheets/one.xml"/>'
                                       f'<Relationship Id="c" Type="{REL}/sharedStrings" Target="sharedStrings.xml"/>'
                                       f'<Relationship Id="d" Type="{REL}/styles" Target="/xl/styles.xml"/></Relationships>').encode(),
        "xl/styles.xml": b'<styleSheet><cellStyleXfs><xf numFmtId="14"/></cellStyleXfs><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        "xl/sharedStrings.xml": ("<sst>" + "".join(f"<si>{s}</si>" for s in strings) + "</sst>").encode(),
        "xl/worksheets/one.xml": ('<x:worksheet xmlns:x="m"><x:sheetData>' + cells(1, *(shared(i) for i in range(7))) + cells(
            3, shared(7), "<x:c><x:v>0.10000000000000001</x:v></x:c>", '<x:c s="1"><x:v>43889</x:v></x:c>', "<x:c><x:f>1+1</x:f><x:v>2</x:v></x:c>",
            '<x:c t="b"><x:v>1</x:v></x:c>', '<x:c t="str"><x:f>A1</x:f><x:v>saved</x:v></x:c>', '<x:c t="e"><x:f>1/0</x:f><x:v>#DIV/0!</x:v></x:c>')
            + cells(4, "", "<x:c><x:v>1.2345678901234568E+16</x:v></x:c>", "", "<x:c><x:f>1+1</x:f></x:c>") + "</x:sheetData></x:worksheet>").encode(),
    })
    stage = runner.run("inspect", path, "xlsx")
    assert stage.table.rows() == [("New Aville", "0.1", "2024-02-29", "2", "true", "saved", "#DIV/0!", 1), ("", "12345678901234568", "", "", "", "", "", 2)]
    assert any("1 formula cell has no saved result" in w for w in stage.result.warnings)


def test_hostile_workbooks(runner, tmp_path):
    good = as_xlsx(tmp_path / "good.xlsx")
    sheet = "xl/worksheets/sheet1.xml"
    entity = b'<!DOCTYPE x [<!ENTITY a "' + SECRET.encode() + b'"><!ENTITY b "&a;&a;">]>'
    cases = {
        "entities": (lambda m: m.update({sheet: m[sheet].replace(b"<worksheet", entity + b"<worksheet", 1)}), ErrorCode.STRUCTURE_INVALID),
        "style entities": (lambda m: m.update({"xl/styles.xml": entity + b"<styleSheet/>"}), ErrorCode.STRUCTURE_INVALID),
        "macros": (lambda m: m.update({"xl/vbaProject.bin": b"x"}), ErrorCode.UNSUPPORTED_FORMAT),
        "macro type": (lambda m: m.update({"[Content_Types].xml": m["[Content_Types].xml"].replace(
            b"spreadsheetml.sheet.main", b"ms-excel.sheet.macroEnabled.main")}), ErrorCode.UNSUPPORTED_FORMAT),
        "binary": (lambda m: m.update({"xl/workbook.bin": b"x"}), ErrorCode.UNSUPPORTED_FORMAT),
        "traversal": (lambda m: m.update({"../../evil": b"x"}), ErrorCode.STRUCTURE_INVALID),
        "document": (lambda m: {"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<x/>"}, ErrorCode.UNSUPPORTED_FORMAT),
        "far row": (lambda m: m.update({sheet: m[sheet].replace(b'<row r="2"', b'<row r="99999999"')}), ErrorCode.STRUCTURE_INVALID),
        "bad string": (lambda m: m.update({sheet: m[sheet].replace(b'<c r="B2"', b'<c t="s" r="B2"')}), ErrorCode.STRUCTURE_INVALID),
        "cut short": (lambda m: m.update({sheet: m[sheet][:900]}), ErrorCode.STRUCTURE_INVALID),
    }
    for name, (change, code) in cases.items():
        fails(runner, rebuilt(good, tmp_path / f"{name}.xlsx", change), "xlsx", code)


def test_workbook_limits(runner, tmp_path):
    wide = as_xlsx(tmp_path / "wide.xlsx", [[f"c{i}" for i in range(501)], list(range(501))])
    fails(runner, wide, "xlsx", ErrorCode.LIMIT_EXCEEDED)
    good = as_xlsx(tmp_path / "good.xlsx")
    runner.limits = Limits(max_rows=5)
    fails(runner, good, "xlsx", ErrorCode.LIMIT_EXCEEDED)
    runner.limits = Limits()
    bomb = rebuilt(good, tmp_path / "bomb.xlsx", lambda m: m.update({"xl/worksheets/sheet1.xml": b"<worksheet><sheetData>" + b" " * 100_000_000}))
    assert "200 times" in fails(runner, bomb, "xlsx", ErrorCode.LIMIT_EXCEEDED)


def test_links_to_other_files_are_mentioned_not_followed(runner, tmp_path):
    path = rebuilt(as_xlsx(tmp_path / "good.xlsx"), tmp_path / "a.xlsx", lambda m: m.update({"xl/externalLinks/externalLink1.xml": b"<x/>"}))
    assert any("links to other files" in w for w in preview(path, "xlsx")["warnings"])


def ole(streams: dict[str, bytes]) -> bytes:
    """The container of an older Office file: a header, one sector table, one directory and the streams."""
    entries, body, table, number = b"", b"", [0xFFFFFFFD, 0xFFFFFFFE], 2
    for name, data in streams.items():
        data = data.ljust(4096, b"\0")
        count = -(-len(data) // 512)
        entries += (name.encode("utf-16-le").ljust(64, b"\0") + struct.pack("<HB", 2 * len(name) + 2, 2)).ljust(116, b"\0") + struct.pack("<III", number, len(data), 0)
        table += [*range(number + 1, number + count), 0xFFFFFFFE]
        body, number = body + data.ljust(512 * count, b"\0"), number + count
    head = bytearray(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1".ljust(76, b"\0") + struct.pack("<109I", 0, *[0xFFFFFFFF] * 108))
    for at, layout, value in ((30, "<H", 9), (44, "<I", 1), (48, "<I", 1), (56, "<I", 4096), (60, "<I", 0xFFFFFFFE), (68, "<I", 0xFFFFFFFE)):
        struct.pack_into(layout, head, at, value)
    return bytes(head) + struct.pack("<128I", *table, *[0xFFFFFFFF] * (128 - len(table))) + entries.ljust(512, b"\0") + body


def test_older_workbooks_that_are_refused(runner, csv_file):
    locked = struct.pack("<HHI", 0x0809, 4, 0) + struct.pack("<HH", 0x002F, 0)
    for kind, streams, words in (("xlsx", {"EncryptionInfo": b"", "EncryptedPackage": b""}, "password"), ("xls", {"Workbook": locked}, "password"),
                                 ("xls", {"Workbook": b"", "_VBA_PROJECT_CUR": b""}, "macros"), ("xls", {"WordDocument": b""}, "not an Excel workbook"),
                                 ("xlsx", {"Workbook": b""}, "older .xls")):
        assert words in fails(runner, csv_file(ole(streams), "a"), kind, ErrorCode.UNSUPPORTED_FORMAT)


def test_older_workbook_values_and_far_apart_cells(runner, csv_file):
    stage = runner.run("inspect", SAMPLES / "values.xls", "xls")
    assert stage.table.rows() == [("12345.5", "04:05:06", "", 1), ("1000000000000001", "", "", 2), ("123", "30:00:00", "", 3)]
    notes = " ".join(stage.result.warnings)
    assert "1 cell holds an error" in notes and "1 formula has an empty saved result" in notes
    content = bytearray((SAMPLES / "values.xls").read_bytes())
    struct.pack_into("<HH", content, content.index(struct.pack("<d", 1e15 + 1)) - 6, 65535, 65535)
    fails(runner, csv_file(bytes(content), "far.xls"), "xls", ErrorCode.LIMIT_EXCEEDED)
    content = bytearray((SAMPLES / "values.xls").read_bytes())
    struct.pack_into("<I", content, content.index(struct.pack("<HHIIHH", 0x0200, 14, 0, 4, 0, 3)) + 4, 9)  # the first row is after the last
    fails(runner, csv_file(bytes(content), "size.xls"), "xls", ErrorCode.STRUCTURE_INVALID)


# ---------------------------------------------------------------- archives and size


def test_zip_rules(runner, tmp_path):
    table = as_csv()
    cases = [
        ({"a.csv": table, "b.csv": table}, ErrorCode.UNSUPPORTED_FORMAT), ({}, ErrorCode.EMPTY_FILE), ({"../a.csv": table}, ErrorCode.STRUCTURE_INVALID),
        ({"C:/a.csv": table}, ErrorCode.STRUCTURE_INVALID), ({"a.zip": table}, ErrorCode.UNSUPPORTED_FORMAT), ({"a.csv.gz": table}, ErrorCode.UNSUPPORTED_FORMAT),
        ({"a.pdf": table}, ErrorCode.UNSUPPORTED_FORMAT), ({f"{SECRET}.exe": table}, ErrorCode.UNSUPPORTED_FORMAT),
        ({"a.csv": b"PK\x03\x04"}, ErrorCode.UNSUPPORTED_FORMAT), ({"a.parquet": b"nope"}, ErrorCode.STRUCTURE_INVALID),
    ]
    for number, (members, code) in enumerate(cases):
        fails(runner, zipped(tmp_path / f"{number}.zip", members), "zip", code)
    fails(runner, zipped(tmp_path / "method.zip", {"a.csv": table}, zipfile.ZIP_BZIP2), "zip", ErrorCode.UNSUPPORTED_FORMAT)
    locked = bytearray(zipped(tmp_path / "locked.zip", {"a.csv": table}).read_bytes())
    locked[6] |= 1
    locked[locked.index(b"PK\x01\x02") + 8] |= 1
    (tmp_path / "locked.zip").write_bytes(locked)
    assert "password" in fails(runner, tmp_path / "locked.zip", "zip", ErrorCode.UNSUPPORTED_FORMAT)


@pytest.mark.parametrize("pack", [gzip.compress, bz2.compress, zstd.compress], ids=["gzip", "bzip2", "zstd"])
def test_compressed_bombs_stop_early(runner, csv_file, pack):
    path = csv_file(pack(b"a,b\n" + b"1,2\n" * 5_000_000), "a.csv")
    assert path.stat().st_size < 40_000
    assert "200 times" in fails(runner, path, "csv", ErrorCode.LIMIT_EXCEEDED)


def test_unpacked_size_limit_applies_to_every_container(runner, tmp_path, csv_file):
    runner.limits = Limits(max_expanded_bytes=1500)
    fails(runner, csv_file(gzip.compress(as_csv()), "a.gz"), "csv", ErrorCode.LIMIT_EXCEEDED)
    fails(runner, zipped(tmp_path / "a.zip", {"a.csv": as_csv()}), "zip", ErrorCode.LIMIT_EXCEEDED)
    for name, kind in (("table.avro", "avro"), ("table.orc", "orc")):
        with pytest.raises(LunaError) as caught:
            runner.limits = Limits(max_expanded_bytes=1200)
            runner.run("inspect", SAMPLES / name, kind)
        assert caught.value.code == ErrorCode.LIMIT_EXCEEDED


def test_a_binary_table_in_a_zip_keeps_the_upload_limit(runner, tmp_path):
    path = write(tmp_path, "workbook.zip")
    runner.limits = Limits(max_upload_bytes=2000)
    assert "too large once it is unpacked" in fails(runner, path, "zip", ErrorCode.LIMIT_EXCEEDED)


def zigzag(value: int) -> bytes:
    value, out = value << 1, b""
    while value > 0x7F:
        out, value = out + bytes([value & 0x7F | 0x80]), value >> 7
    return out + bytes([value])


def avro(schema: dict, codec: bytes, count: int, block: bytes) -> bytes:
    text = json.dumps(schema).encode()
    meta = b"".join(zigzag(len(x)) + x for x in (b"avro.schema", text, b"avro.codec", codec))
    return b"Obj\x01" + zigzag(2) + meta + b"\0" + b"s" * 16 + zigzag(count) + zigzag(len(block)) + block + b"s" * 16


def test_avro_and_arrow_sizes_are_checked_before_decoding(runner, csv_file):
    schema = {"type": "record", "name": "r", "fields": [{"name": "a", "type": "string"}]}
    squeeze = zlib.compressobj(9, zlib.DEFLATED, -15)
    bomb = squeeze.compress(b"\0" * 100_000_000) + squeeze.flush()
    fails(runner, csv_file(avro(schema, b"deflate", 1000, bomb), "a"), "avro", ErrorCode.LIMIT_EXCEEDED)
    fails(runner, csv_file(avro(schema, b"null", 10**12, b"\0"), "a"), "avro", ErrorCode.LIMIT_EXCEEDED)
    fails(runner, csv_file(avro(schema, b"zstandard", 1, b"\0"), "a"), "avro", ErrorCode.UNSUPPORTED_FORMAT)
    mixed = schema | {"fields": [{"name": "a", "type": ["string", "long"]}]}
    fails(runner, csv_file(avro(mixed, b"null", 1, b"\0\0"), "a"), "avro", ErrorCode.UNSUPPORTED_FORMAT)

    out = io.BytesIO()
    pl.DataFrame({"a": [7] * 50_000}).write_ipc(out, compression="zstd")
    content = out.getvalue()
    at = content.index(struct.pack("<q", 400_000))  # the unpacked size the only buffer declares
    fails(runner, csv_file(content[:at] + struct.pack("<q", 1 << 40) + content[at + 8 :], "a"), "arrow", ErrorCode.LIMIT_EXCEEDED)
