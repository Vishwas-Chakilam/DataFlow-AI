"""YAML from customers: plain values only. No tags, anchors, aliases, repeated keys or deep nesting."""

from __future__ import annotations

from typing import Any

import yaml

MAX_DEPTH = 24


class UnsafeYaml(ValueError):
    """The message is safe to show: it holds a line number, never the text."""


class _Strict:
    depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        line = self.peek_event().start_mark.line + 1  # type: ignore[attr-defined]
        if self.check_event(yaml.AliasEvent) or getattr(self.peek_event(), "anchor", None):  # type: ignore[attr-defined]
            raise UnsafeYaml(f"Line {line}: “&” and “*” references are not allowed. Write the value out.")
        if getattr(self.peek_event(), "tag", None) is not None:  # type: ignore[attr-defined]
            raise UnsafeYaml(f"Line {line}: “!” tags are not allowed.")
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise UnsafeYaml(f"Line {line}: this is nested too deeply.")
        try:
            return super().compose_node(parent, index)  # type: ignore[misc]
        finally:
            self.depth -= 1

    def construct_mapping(self, node: Any, deep: bool = False) -> dict:
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value == "<<":
                raise UnsafeYaml(f"Line {key.start_mark.line + 1}: a field name must be plain text.")
            if key.value in seen:
                raise UnsafeYaml(f"Line {key.start_mark.line + 1}: this field is written twice.")
            seen.add(key.value)
        return super().construct_mapping(node, deep=deep)  # type: ignore[misc]


class _Text(_Strict, yaml.BaseLoader):
    """Every value stays text, so a version of 1.0 does not turn into a number."""


class _Values(_Strict, yaml.SafeLoader):
    """Numbers and booleans are read as such."""

    # A date stays the text it was written as
    yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:timestamp"] for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def load(text: str, *, as_text: bool = False) -> Any:
    try:
        return yaml.load(text, Loader=_Text if as_text else _Values)  # noqa: S506  both classes build plain values only
    except yaml.MarkedYAMLError as error:
        where = f"Line {error.problem_mark.line + 1}: this" if error.problem_mark else "This"
        raise UnsafeYaml(f"{where} is not valid YAML. Check the spacing, and put quotes around text that contains “: ”.") from None
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        if isinstance(error, UnsafeYaml):
            raise
        raise UnsafeYaml("This is not valid YAML.") from None
