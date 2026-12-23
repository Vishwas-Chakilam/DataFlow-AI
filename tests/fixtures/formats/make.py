# /// script
# requires-python = ">=3.12"
# dependencies = ["fastavro==1.13.1", "pyarrow==26.0.1", "tzdata", "xlwt==1.3.0"]
# ///
"""Write the binary fixtures next to this file: one invented table in formats the tests cannot write.

    uv run --no-project tests/fixtures/formats/make.py

They come from other libraries than the ones that read them, so a shared mistake cannot hide.
xlwt is no longer maintained. It is used here only, never by the product.
"""

import os
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

import fastavro
import tzdata

os.environ.setdefault("TZDIR", str(Path(tzdata.__file__).parent / "zoneinfo"))  # the ORC writer finds none on Windows
import pyarrow as pa
import xlwt
from pyarrow import feather, orc

HERE = Path(__file__).parent
BIG = 9_007_199_254_740_993  # one more than a float can count to
ROWS = [
    {"code": f"{i:03d}", "amount": Decimal(f"{i * 7}.{i:02d}"), "big": BIG + i, "day": date(2024, 1 + i % 12, 1 + i % 28),
     "at": datetime(2024, 3, 1 + i % 28, 9, i, 30, tzinfo=UTC), "ok": i % 3 == 0, "note": None if i % 4 == 0 else f"Café {i}, open"}
    for i in range(1, 25)
]

table = pa.table({k: [r[k] for r in ROWS] for k in ROWS[0]}, schema=pa.schema([
    ("code", pa.string()), ("amount", pa.decimal128(12, 2)), ("big", pa.int64()), ("day", pa.date32()),
    ("at", pa.timestamp("ns", "UTC")), ("ok", pa.bool_()), ("note", pa.string())]))
orc.write_table(table, HERE / "table.orc", compression="zlib")
feather.write_feather(table, HERE / "table.feather", compression="zstd")
with pa.ipc.new_stream(HERE / "table.arrows", table.schema) as out:
    out.write_table(table)

nested = pa.table({
    "id": [1, 2], "where": pa.array([{"city": "Aville", "geo": [1.5, 2.0]}, None], pa.struct([("city", pa.string()), ("geo", pa.list_(pa.float64()))])),
    "seen": pa.array([1_700_000_000_123_456_789, None], pa.timestamp("ns")), "small": pa.array([0.1, None], pa.float32()),
    "old": pa.array([date(1890, 5, 6), date(1969, 12, 31)], pa.date32()),
})
orc.write_table(nested, HERE / "nested.orc")

schema = fastavro.parse_schema({"type": "record", "name": "row", "fields": [
    {"name": "code", "type": "string"},
    {"name": "amount", "type": {"type": "bytes", "logicalType": "decimal", "precision": 12, "scale": 2}},
    {"name": "big", "type": "long"}, {"name": "day", "type": {"type": "int", "logicalType": "date"}},
    {"name": "at", "type": {"type": "long", "logicalType": "timestamp-micros"}}, {"name": "ok", "type": "boolean"},
    {"name": "note", "type": ["null", "string"]}]})
with (HERE / "table.avro").open("wb") as out:
    fastavro.writer(out, schema, ROWS, codec="deflate")

book = xlwt.Workbook()
book.add_sheet("About").write(0, 0, "Invented data")
sheet = book.add_sheet("Data")
styles = {"day": xlwt.easyxf(num_format_str="yyyy-mm-dd"), "at": xlwt.easyxf(num_format_str="yyyy-mm-dd hh:mm:ss")}
for column, name in enumerate(ROWS[0]):
    sheet.write(0, column, name)
    for number, row in enumerate(ROWS, start=1):
        value = row[name]
        value = str(value) if name == "big" else value.replace(tzinfo=None) if name == "at" else value
        if value is not None:
            sheet.write(number, column, value, styles.get(name, xlwt.Style.default_style))
book.save(str(HERE / "table.xls"))

book = xlwt.Workbook()
sheet = book.add_sheet("Data")
elapsed = xlwt.easyxf(num_format_str="[h]:mm:ss")
for number, row in enumerate([["n", "when", "check"], [12345.5, time(4, 5, 6), xlwt.Formula("1+1")], [1e15 + 1, None, None]]):
    for column, value in enumerate(row):
        if value is not None:
            sheet.write(number, column, value, xlwt.easyxf(num_format_str="hh:mm:ss") if isinstance(value, time) else xlwt.Style.default_style)
sheet.write(3, 0, 123)
sheet.write(3, 1, 1.25, elapsed)
sheet.row(2).set_cell_error(2, "#DIV/0!")
book.save(str(HERE / "values.xls"))
