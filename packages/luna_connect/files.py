"""Which files an import accepts, by name. Inspection checks the content again."""

from luna_domain import formats
from luna_domain.contracts import FileFormat


def format_of(name: str) -> FileFormat | None:
    """The formats an upload accepts, except .txt: beside data, those are mostly notes."""
    return None if name.lower().endswith(".txt") else formats.format_of(name)
