"""The Agent Skills validator, for built-in and customer skills alike."""

from __future__ import annotations

import io
import stat
import zipfile
from pathlib import Path

import pytest

from luna_domain import plugin_format
from luna_domain import skill_format as f
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.safe_yaml import UnsafeYaml, load

BUILT_IN = Path(__file__).parents[2] / "packages/luna_agent/skills"


def text(front="name: my-skill\ndescription: Does a thing. Use when needed.", body="1. Do it."):
    return f"---\n{front}\n---\n\n{body}\n"


def zipped(files: dict[str, bytes | str], **attributes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", attributes.get("compression", zipfile.ZIP_DEFLATED)) as archive:
        for name, content in files.items():
            entry = zipfile.ZipInfo("x")
            entry.filename = entry.orig_filename = name
            entry.compress_type = attributes.get("compression", zipfile.ZIP_DEFLATED)
            entry.external_attr = attributes.get("mode", stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, content)
    return buffer.getvalue()


def refusal(call, *args, **kwargs) -> str:
    with pytest.raises(LunaError) as caught:
        call(*args, **kwargs)
    assert caught.value.code is ErrorCode.VALIDATION_FAILED and caught.value.details["fields"]
    return " ".join(p["message"] for p in caught.value.details["fields"])


@pytest.mark.parametrize("folder", sorted(p.name for p in BUILT_IN.iterdir() if (p / "SKILL.md").exists()))
def test_built_in_skills_follow_the_same_rules(folder):
    skill = f.parse((BUILT_IN / folder / "SKILL.md").read_text(encoding="utf-8"), folder=folder)
    assert skill.name == folder and f.hints(skill) == []


def test_the_starter_is_valid_and_needs_no_hints():
    starter = f.parse(f.STARTER)
    assert f.hints(starter) == [] and starter.metadata == {"version": "1.0"}
    for part in ("## When to use", "## Steps", "## Gotchas", "## Example", "## Check before you finish"):
        assert part in starter.body


@pytest.mark.parametrize(("front", "message"), [
    ("description: d", "Add a name"), ("name: a\n", "Add a description"), ("name: a\ndescription: ''", "Add a description"),
    (f"name: {'a' * 65}\ndescription: d", "65 characters"), (f"name: a\ndescription: {'d' * 1025}", "1,025 characters"),
    *((f"name: '{bad}'\ndescription: d", "single hyphens") for bad in ("-a", "a-", "a--b", "My-Skill", "a_b", "a b", "é")),
    (f"name: a\ndescription: d\ncompatibility: {'c' * 501}", "at most 500"), ("name: a\ndescription: d\nmetadata: text", "“metadata”"),
    ("name: a\ndescription: d\nmetadata:\n  k: [1]", "“metadata”"), ("name: a\ndescription: d\nversion: 1", "“version” is not a skill field"),
    ("name: a\ndescription: [d]", "one line of text"), ("name: a\nname: b\ndescription: d", "written twice"),
    ("name: a\ndescription: Use when: this breaks", "not valid YAML"), ("name: &x a\ndescription: *x", "references are not allowed"),
    ("name: !!python/object/apply:os.system [x]\ndescription: d", "tags are not allowed"), ("- a\n- b", "list of fields"),
])
def test_each_broken_rule_has_its_own_message(front, message):
    assert message in refusal(f.parse, text(front))


def test_body_rules_and_every_problem_at_once():
    assert "501 lines" in refusal(f.parse, text(body="\n".join(["x"] * 501)))
    assert f.parse(text(body="\n".join(["x"] * 499)))
    assert "tokens" in refusal(f.parse, text(body="word " * 4200))
    assert "Write the instructions" in refusal(f.parse, text(body=""))
    assert "hidden characters" in refusal(f.parse, text(body="Safe \u202e text"))
    assert "two “---” lines" in refusal(f.parse, "# No front matter")
    both = refusal(f.parse, text("name: A\nlicense: [x]"))
    assert "single hyphens" in both and "Add a description" in both and "license" in both
    assert "must match" in refusal(f.parse, text(), folder="other")


def test_windows_line_ends_and_a_byte_order_mark_are_fine():
    assert f.parse("\ufeff" + text().replace("\n", "\r\n")).body == "1. Do it."


def test_a_folder_survives_export_and_import():
    skill = f.parse(text("name: my-skill\ndescription: 'Note: use when needed'\nlicense: MIT\ncompatibility: Any\nallowed-tools: Bash(git:*) Read\nmetadata:\n  version: '1.0'\n  on: 'yes'",
                         "1. Read references/terms.md"),
                    files={"references/terms.md": "# Terms – ß\n", "assets/limits.csv": "a,b\n1,2\n", "LICENSE.txt": "MIT"})
    data = f.write_zip(skill)
    assert f.read_zip(data) == skill and data == f.write_zip(skill)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == ["my-skill/SKILL.md", "my-skill/LICENSE.txt", "my-skill/assets/limits.csv", "my-skill/references/terms.md"]


def test_a_zip_without_the_folder_and_with_system_files_is_read():
    assert f.read_zip(zipped({"SKILL.md": text(), "references/a.md": "x", "__MACOSX/._SKILL.md": b"\xff\x00"})).files == {"references/a.md": "x"}
    assert f.read_zip(zipped({"my-skill/SKILL.md": text(), "my-skill/.DS_Store": b"\xff"})).name == "my-skill"


@pytest.mark.parametrize(("files", "message"), [
    ({"my-skill/scripts/run.py": "print(1)"}, "Scripts don't run here"), ({"my-skill/Scripts/readme.md": "x"}, "Scripts don't run here"),
    ({"my-skill/references/run.sh": "echo"}, "not a text file we accept"), ({"my-skill/references/run.md": "#!/bin/sh\n"}, "is a script"),
    ({"my-skill/references/deep/a.md": "x"}, "directly in references/"), ({"my-skill/notes.md": "x"}, "directly in references/"),
    ({"../evil.md": "x"}, "leaves the skill folder"), ({"/etc/passwd": "x"}, "leaves the skill folder"), ({"my-skill/../../x.md": "x"}, "leaves the skill folder"),
    ({"my-skill\\references\\a.md": "x"}, "leaves the skill folder"), ({"C:/a.md": "x"}, "leaves the skill folder"), ({"other/a.md": "x"}, "files next to it"),
    ({"my-skill/references/a.md": b"\xff\xfe\x00"}, "not text"), ({"my-skill/references/a.md": "a\x00b"}, "hidden characters"),
    ({"my-skill/references/a.md": "x", "my-skill/references/A.md": "y"}, "same name"), ({"other/SKILL.md": text()}, "more than one skill"),
    ({f"my-skill/references/{i}.md": "x" for i in range(21)}, "up to 20 files"), ({f"my-skill/references/{i}.md": "x" for i in range(90)}, "91 entries"),
    ({"my-skill/references/bomb.md": "0" * 5_000_000}, "up to 64 KB"), ({f"my-skill/references/{i}.md": "0" * 60_000 for i in range(6)}, "up to 256 KB"),
])
def test_an_unsafe_or_wrong_zip_is_refused(files, message):
    assert message in refusal(f.read_zip, zipped({"my-skill/SKILL.md": text(), **files}))


def test_links_passwords_odd_compression_and_broken_zips_are_refused():
    assert "link to another file" in refusal(f.read_zip, zipped({"my-skill/SKILL.md": "/etc/passwd"}, mode=stat.S_IFLNK | 0o777))
    assert "compression method" in refusal(f.read_zip, zipped({"my-skill/SKILL.md": text()}, compression=zipfile.ZIP_BZIP2))
    locked = bytearray(zipped({"my-skill/SKILL.md": text()}))
    locked[locked.index(b"PK\x01\x02") + 8] |= 1
    assert "password" in refusal(f.read_zip, bytes(locked))
    whole = zipped({"my-skill/SKILL.md": text()})
    for broken in (b"", b"not a zip", whole[:-30], whole[:40] + b"\x00" * 20 + whole[60:]):
        assert "could not be read" in refusal(f.read_zip, broken)
    assert "Zip one skill folder" in refusal(f.read_zip, zipped({"readme.md": "x"}))
    assert "larger than 512 KB" in refusal(f.read_zip, b"0" * (512 * 1024 + 1))


def test_hints_are_gentle_and_specific():
    skill = f.parse(text("name: a\ndescription: Invoice things.", "\n".join(["Some advice."] * 250)))
    assert len(f.hints(skill)) == 4 and "Use when" in f.hints(skill)[0]


def test_yaml_values_stay_plain():
    assert load("a: 2026-01-01\nb: 1.5\nc: true") == {"a": "2026-01-01", "b": 1.5, "c": True}
    for bad in ("a: [" * 200, "{a: 1, a: 2}", "x: &a [*a]", "<<: {a: 1}", "? [a]\n: 1", "a: !!binary aGk="):
        with pytest.raises(UnsafeYaml):
            load(bad)


@pytest.mark.parametrize("escape", ["\\U000E0041", "\\u202e", "\\x07", "\\u2066", "\\ud800"])
def test_a_yaml_escape_cannot_carry_hidden_characters(escape):
    hidden, front = f'"a{escape}b"', "name: my-skill\ndescription: Does a thing. Use when needed.\n"
    for field in (f"license: {hidden}", f"compatibility: {hidden}", f"allowed-tools: {hidden}", f"metadata:\n  k: {hidden}", f"metadata:\n  {hidden}: v"):
        assert "hidden characters" in refusal(f.parse, text(front + field))
    assert "hidden characters" in refusal(f.parse, text(f"name: my-skill\ndescription: {hidden}"))
    good = "format: luna-plugin/1\nname: a\nversion: '1'\ndescription: d\npresets:\n  - {stage: missing, option: max_missing_fraction, value: 0.2}\n"
    assert plugin_format.parse(good.encode()).name == "a"
    for bad in (good.replace("description: d", f"description: {hidden}"), good + f"publisher: {hidden}\n", good + f"workflow:\n  name: {hidden}\n  graph: {{}}\n",
                good + f"skill_files:\n  references/a.md: {hidden}\n"):
        assert "hidden characters" in refusal(plugin_format.parse, bad.encode())
