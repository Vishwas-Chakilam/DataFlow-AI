"""Agent Skills (agentskills.io): one validator for the built-in skills and for the ones customers add.

A skill is text: SKILL.md, plus optional text files in references/ and assets/. Nothing in it ever runs and no link in it
is fetched. Pure functions: a zip is read in memory with every size checked while reading.
"""

from __future__ import annotations

import io
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass, field

import yaml

from .errors import ErrorCode, LunaError
from .safe_yaml import UnsafeYaml, load

MAX_NAME, MAX_DESCRIPTION, MAX_COMPATIBILITY = 64, 1024, 500
MAX_LINES, MAX_TOKENS, CHARS_PER_TOKEN = 500, 5000, 4
MAX_FILES, MAX_FILE_BYTES, MAX_SKILL_BYTES, MAX_ZIP_BYTES = 20, 64 * 1024, 256 * 1024, 512 * 1024
FIELDS = ("name", "description", "license", "compatibility", "metadata", "allowed-tools")
TEXT_FILES = (".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml")

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FILE = re.compile(r"(references|assets)/[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}")
_FRONT = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
# Control characters, text-direction overrides and invisible tag characters can hide text from the person reading a skill
_HIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff\U000e0000-\U000e007f]")
_JUNK = ("__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini")
_LICENSES = ("LICENSE", "LICENSE.txt", "LICENSE.md")
NO_SCRIPTS = "Scripts don't run here, so a skill that contains them is not accepted. Remove the scripts/ folder and describe the steps in words."


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    allowed_tools: str | None = None  # kept and shown; it never grants anything here
    files: dict[str, str] = field(default_factory=dict)  # "references/terms.md" -> text


class _Problems(list):
    def add(self, field_name: str, message: str) -> None:
        self.append({"field": field_name, "message": message})

    def check(self) -> None:
        if self:
            count = "one problem" if len(self) == 1 else f"{len(self)} problems"
            raise LunaError(ErrorCode.VALIDATION_FAILED, f"This skill has {count} to fix. {self[0]['message']}", details={"fields": list(self)})


def hidden(value: object) -> bool:
    """Whether a text, or any name or text inside a list or mapping, holds characters a reader does not see."""
    if isinstance(value, dict):
        return any(hidden(k) or hidden(v) for k, v in value.items())
    if isinstance(value, list):
        return any(hidden(v) for v in value)
    return isinstance(value, str) and bool(_HIDDEN.search(value))


def tokens(text: str) -> int:
    """A rough count, about four characters to a token."""
    return -(-len(text) // CHARS_PER_TOKEN)


def _clean(text: str) -> str:
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def parse(text: str, *, folder: str | None = None, files: dict[str, str] | None = None) -> Skill:
    """Read SKILL.md, or raise one error that lists every broken rule."""
    problems, text = _Problems(), _clean(text)
    if len(text.encode()) > MAX_FILE_BYTES:
        problems.add("text", f"SKILL.md is larger than {MAX_FILE_BYTES // 1024} KB. Move detail into files in references/.")
    if _HIDDEN.search(text):
        problems.add("text", "SKILL.md contains hidden characters. Paste it again as plain text.")
    front = _FRONT.match(text)
    if front is None:
        problems.add("text", "SKILL.md must start with a block between two “---” lines that gives at least a name and a description.")
    problems.check()
    assert front
    try:
        given = load(front[1], as_text=True)
    except UnsafeYaml as error:
        problems.add("text", str(error))
        problems.check()
    if not isinstance(given, dict):
        problems.add("text", "The block between the “---” lines must be a list of fields, such as “name: my-skill”.")
        problems.check()

    # Checked again after decoding, because YAML can write any character as an escape such as \u202e
    for name, value in given.items():
        if hidden(name) or hidden(value):
            problems.add(name if name in FIELDS else "text", "One of the fields contains hidden characters. Type it again as plain text.")
    problems.check()
    for unknown in [k for k in given if k not in FIELDS]:
        problems.add("text", f"“{unknown[:40]}” is not a skill field. Use {', '.join(FIELDS)}, or put it under metadata.")
    values = {}
    for name in ("name", "description", "license", "compatibility", "allowed-tools"):
        value = given.get(name)
        if value is not None and not isinstance(value, str):
            problems.add(name, f"“{name}” must be one line of text.")
            value = None
        values[name] = (value or "").strip()
    _check_name(problems, values["name"], folder)
    if not values["description"]:
        problems.add("description", "Add a description: what the skill does and when to use it.")
    elif len(values["description"]) > MAX_DESCRIPTION:
        problems.add("description", f"The description is {len(values['description']):,} characters. The limit is {MAX_DESCRIPTION:,}.")
    if len(values["compatibility"]) > MAX_COMPATIBILITY:
        problems.add("compatibility", f"“compatibility” can be at most {MAX_COMPATIBILITY} characters.")
    for name in ("license", "allowed-tools"):
        if len(values[name]) > MAX_COMPATIBILITY:
            problems.add(name, f"“{name}” can be at most {MAX_COMPATIBILITY} characters.")
    metadata = given.get("metadata") or {}
    if not isinstance(metadata, dict) or any(not isinstance(v, str) for v in metadata.values()):
        problems.add("metadata", "“metadata” must be a list of names with one line of text each.")
        metadata = {}
    elif len(metadata) > 30 or any(len(k) > 100 or len(v) > 1000 for k, v in metadata.items()):
        problems.add("metadata", "“metadata” can hold up to 30 entries of up to 1,000 characters.")

    body = text[front.end():].strip("\n")
    lines = body.count("\n") + 1
    if not body.strip():
        problems.add("text", "Write the instructions below the second “---” line.")
    if lines >= MAX_LINES:
        problems.add("text", f"The instructions have {lines:,} lines. Keep them under {MAX_LINES} and move detail into references/.")
    if tokens(body) > MAX_TOKENS:
        problems.add("text", f"The instructions are about {tokens(body):,} tokens long. Keep them under about {MAX_TOKENS:,} and move detail into references/.")
    checked = _check_files(problems, files or {}, len(text.encode()))
    problems.check()
    return Skill(name=values["name"], description=values["description"], body=body, license=values["license"] or None,
                 compatibility=values["compatibility"] or None, metadata=metadata, allowed_tools=values["allowed-tools"] or None, files=checked)


def _check_name(problems: _Problems, name: str, folder: str | None) -> None:
    if not name:
        problems.add("name", "Add a name, such as “invoice-review”.")
    elif len(name) > MAX_NAME:
        problems.add("name", f"The name is {len(name)} characters. The limit is {MAX_NAME}.")
    elif not _NAME.fullmatch(name):
        problems.add("name", "Use only a-z, 0-9 and single hyphens in the name, and do not start or end with a hyphen.")
    elif folder is not None and folder != name:
        problems.add("name", f"The folder is called “{folder[:64]}” but the skill is called “{name}”. They must match.")


def _check_files(problems: _Problems, files: dict[str, str], used: int) -> dict[str, str]:
    checked = {}
    if len(files) > MAX_FILES:
        problems.add("files", f"A skill can have up to {MAX_FILES} files besides SKILL.md.")
    if len({p.lower() for p in files}) != len(files):
        problems.add("files", "Two files have the same name.")
    for path, content in files.items():
        shown = path[:80]
        content = _clean(content)
        if path.split("/")[0].lower() == "scripts":
            problems.add("files", NO_SCRIPTS)
            break
        if path not in _LICENSES and (not _FILE.fullmatch(path) or path.endswith((" ", "."))):
            problems.add("files", f"“{shown}” is not allowed. Put files directly in references/ or assets/, with plain names.")
        elif path not in _LICENSES and not path.lower().endswith(TEXT_FILES):
            problems.add("files", f"“{shown}” is not a text file we accept. Use {', '.join(TEXT_FILES)}.")
        elif content.startswith("#!"):
            problems.add("files", f"“{shown}” is a script. {NO_SCRIPTS}")
        elif len(content.encode()) > MAX_FILE_BYTES:
            problems.add("files", f"“{shown}” is larger than {MAX_FILE_BYTES // 1024} KB.")
        elif _HIDDEN.search(content):
            problems.add("files", f"“{shown}” contains hidden characters or is not a text file.")
        else:
            checked[path] = content
            used += len(content.encode())
    if used > MAX_SKILL_BYTES:
        problems.add("files", f"The whole skill is larger than {MAX_SKILL_BYTES // 1024} KB.")
    return dict(sorted(checked.items()))


def _refuse(message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": "files", "message": message}]})


def read_zip(data: bytes) -> Skill:
    """Read a zip of one skill folder. Nothing is written to disk, and sizes are measured, not believed."""
    if len(data) > MAX_ZIP_BYTES:
        raise _refuse(f"This zip is larger than {MAX_ZIP_BYTES // 1024} KB.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _read(archive)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, UnicodeDecodeError, OSError, ValueError) as error:
        if isinstance(error, UnicodeDecodeError):
            raise _refuse("One of the files is not text. Save it as UTF-8 text, or leave it out.") from None
        raise _refuse("This zip could not be read. Zip the skill folder again.") from None


def _read(archive: zipfile.ZipFile) -> Skill:
    entries, files, total = archive.infolist(), {}, 0
    if len(entries) > 4 * MAX_FILES:
        raise _refuse(f"This zip holds {len(entries)} entries. A skill can have up to {MAX_FILES} files besides SKILL.md.")
    for entry in entries:
        name = entry.orig_filename  # zipfile tidies `filename`, which would hide a backslash or a NUL
        parts = name.rstrip("/").split("/")
        if parts[0] in _JUNK or parts[-1] in _JUNK:
            continue
        if not name or name.startswith("/") or any(c in name for c in "\\:\0") or any(p in ("", ".", "..") for p in parts):
            raise _refuse("This zip contains a path that leaves the skill folder. Zip the folder again.")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise _refuse("This zip contains a link to another file. Put the file itself in the folder.")
        if entry.flag_bits & 1:
            raise _refuse("This zip is protected with a password. Zip the folder again without one.")
        if entry.is_dir():
            continue
        if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _refuse("This zip uses a compression method we do not read. Zip the folder again the usual way.")
        if name in files:
            raise _refuse("Two files in this zip have the same name.")
        with archive.open(entry) as stream:
            content = stream.read(MAX_FILE_BYTES + 1)
        total += len(content)
        if len(content) > MAX_FILE_BYTES or total > MAX_SKILL_BYTES:
            raise _refuse(f"A file can be up to {MAX_FILE_BYTES // 1024} KB and the whole skill up to {MAX_SKILL_BYTES // 1024} KB.")
        files[name] = content
    if any(p == "scripts" for n in files for p in n.lower().split("/")[:-1]):
        raise _refuse(NO_SCRIPTS)
    found = [n for n in files if n.split("/")[-1] == "SKILL.md" and n.count("/") <= 1]
    if len(found) != 1:
        raise _refuse("Zip one skill folder with a SKILL.md file inside it." if not found else "This zip holds more than one skill. Add them one at a time.")
    folder, _, _ = found[0].rpartition("/")
    prefix = f"{folder}/" if folder else ""
    if any(not n.startswith(prefix) for n in files):
        raise _refuse("Zip only the skill folder. There are files next to it.")
    text = {n.removeprefix(prefix): c.decode("utf-8-sig") for n, c in files.items()}
    return parse(text.pop("SKILL.md"), folder=folder or None, files=text)


def render(skill: Skill) -> str:
    """SKILL.md as other Agent Skills tools read it."""
    front: dict[str, object] = {"name": skill.name, "description": skill.description}
    front |= {k: v for k, v in (("license", skill.license), ("compatibility", skill.compatibility), ("metadata", skill.metadata),
                                ("allowed-tools", skill.allowed_tools)) if v}
    return f"---\n{yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=10_000)}---\n\n{skill.body}\n"


def write_zip(skill: Skill) -> bytes:
    """A standard skill folder. The same skill always gives the same bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in {"SKILL.md": render(skill), **skill.files}.items():
            entry = zipfile.ZipInfo(f"{skill.name}/{path}", (1980, 1, 1, 0, 0, 0))
            entry.external_attr, entry.compress_type = (stat.S_IFREG | 0o644) << 16, zipfile.ZIP_DEFLATED
            archive.writestr(entry, text.encode())
    return buffer.getvalue()


def hints(skill: Skill) -> list[str]:
    """Suggestions that never block saving."""
    found = []
    if not re.search(r"\b(when|whenever|before|after|if|use (this|it|for|to|on|only|with|in))\b", skill.description, re.I):
        found.append("The description does not say when to use the skill. Luna chooses skills by their description, so add “Use when …”.")
    if len(skill.description) < 40:
        found.append("The description is very short. Say what the skill does and when it helps.")
    if skill.body.count("\n") >= 200 or tokens(skill.body) > MAX_TOKENS // 2:
        found.append("The instructions are long. Keep what is always needed here and move the rest into references/.")
    if not re.search(r"^\s*1[.)] ", skill.body, re.M):
        found.append("There are no numbered steps. A short procedure is easier to follow than advice.")
    return found


STARTER = """---
name: invoice-review
description: Checks an invoice file before a late-payment analysis. Use when a file has one row per invoice, or when someone asks which invoices may be paid late.
metadata:
  version: "1.0"
---

# Invoice review

## When to use

Use this for files with one row per invoice. Do not use it for payment or bank files.

## Steps

1. Check that an event ID is declared. If it is not, keep all rows and say that repeats were counted but not merged.
2. Hold back records that share an ID but disagree. This is the default; ask for a review only if more than 1% of rows are affected.
3. Judge missing values before planning a model. Use the 40% limit unless our policy is stricter.
4. Plan a model only when an outcome is declared.

## Gotchas

- Credit notes have negative totals. They are valid and are not mistakes.
- A closing date is filled in after payment, so it gives away the outcome. Never use it to predict.

## Example

A file has 12,000 rows, a declared event ID and 90 conflicting records (0.75%).
Plan: standardize, merge repeats, hold back the 90 records without a review, then check missing values.

## Check before you finish

- Every stage in the plan has a reason.
- No field that is only known after payment is used.
- The plan check reports no errors.
"""
