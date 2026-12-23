"""Which files are accepted, by name. The job checks the content again before reading anything."""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import FileFormat

COMPRESSED = (".gz", ".zst", ".bz2")


@dataclass(frozen=True)
class FormatInfo:
    label: str
    suffixes: tuple[str, ...]
    text: bool = False  # only text formats may also arrive compressed

    @property
    def extensions(self) -> list[str]:
        return [*self.suffixes, *(s + c for s in self.suffixes for c in COMPRESSED if self.text)]


FORMATS: dict[FileFormat, FormatInfo] = {
    FileFormat.CSV: FormatInfo("CSV", (".csv", ".tsv", ".tab", ".psv", ".txt"), text=True),
    FileFormat.XLSX: FormatInfo("Excel", (".xlsx",)),
    FileFormat.XLS: FormatInfo("Excel 97–2003", (".xls",)),
    FileFormat.JSON: FormatInfo("JSON", (".json",), text=True),
    FileFormat.JSONL: FormatInfo("JSON Lines", (".jsonl", ".ndjson"), text=True),
    FileFormat.PARQUET: FormatInfo("Parquet", (".parquet",)),
    FileFormat.ARROW: FormatInfo("Arrow", (".arrow", ".arrows", ".feather", ".ipc")),
    FileFormat.ORC: FormatInfo("ORC", (".orc",)),
    FileFormat.AVRO: FormatInfo("Avro", (".avro",)),
    FileFormat.ZIP: FormatInfo("Zip", (".zip",)),
}
NOT_SUPPORTED = [
    "OpenDocument spreadsheets", "Workbooks with macros or a password", "PDFs", "Images", "Text documents",
]
_BY_SUFFIX = {suffix: kind for kind, info in FORMATS.items() for suffix in info.suffixes}
_MACRO = "Workbooks that can hold macros are not accepted. Save it as .xlsx and upload that."
_DOCUMENT = "Documents and images are not supported. Upload the table itself, for example as .xlsx or .csv."
_ARCHIVE = "This kind of archive is not supported. Upload the table itself, or a .zip that holds only the table."
_REFUSED = {
    **dict.fromkeys((".xlsm", ".xltm", ".xlam", ".xlsb"), _MACRO),
    **dict.fromkeys((".ods", ".fods", ".numbers"), "This spreadsheet type is not supported. Save it as .xlsx and upload that."),
    **dict.fromkeys((".pdf", ".doc", ".docx", ".ppt", ".pptx", ".rtf", ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".webp", ".heic"), _DOCUMENT),
    **dict.fromkeys((".7z", ".rar", ".tar", ".tgz", ".xz"), _ARCHIVE),
    **dict.fromkeys(COMPRESSED, "Only text tables can be compressed. Name the file for what is inside, for example table.csv.gz."),
}


def _suffix(name: str) -> str:
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def format_of(filename: str) -> FileFormat | None:
    suffix = _suffix(filename)
    if suffix in COMPRESSED:
        inner = _BY_SUFFIX.get(_suffix(filename[: -len(suffix)]))
        return inner if inner and FORMATS[inner].text else None
    return _BY_SUFFIX.get(suffix)


def refusal(filename: str) -> str:
    """Why a name is not accepted, and what to do instead. Never repeats the name."""
    return _REFUSED.get(_suffix(filename), (
        "This file type is not supported. Upload an Excel (.xlsx), CSV, JSON, JSON Lines, Parquet, Arrow, ORC or Avro file."
    ))
