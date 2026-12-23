"""The registry of abilities. The agent asks for the list and knows nothing else about them."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError

from luna_domain.assistant import REFERENCE, Source
from luna_domain.contracts import Role, Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import conversations
from luna_platform.db import Row, tx
from luna_platform.identity import Principal

EVERYONE = tuple(Role)


@dataclass
class Context:
    """One call: who asked, in which conversation, and how to record what it used."""

    principal: Principal
    conversation: Row
    message_id: str
    share_categories: bool = False
    _words: dict[str, str] | None = field(default=None, repr=False)

    @property
    def tenant_id(self) -> str:
        return self.principal.tenant_id

    @property
    def project_id(self) -> str:
        return str(self.conversation["project_id"])

    @property
    def conversation_id(self) -> str:
        return str(self.conversation["id"])

    def find(self, conn: Any, reference: str, *kinds: str) -> tuple[str, str]:
        """(kind, id) for a short name, looked up within this conversation's project."""
        match = REFERENCE.fullmatch(reference.strip().strip("[]`\"'"))
        if match is None or (kinds and match.group(1) not in kinds):
            raise LunaError(ErrorCode.VALIDATION_FAILED, f"Use a name from list_data that starts with {' or '.join(k + ':' for k in kinds or ('data', 'run', 'workflow'))}.")
        kind, start = match.groups()
        if kind == "workflow":
            rows = conn.execute("SELECT id FROM workflow_templates WHERE tenant_id = %s AND id::text LIKE %s LIMIT 2", (self.tenant_id, start + "%")).fetchall()
        elif kind == "run":
            rows = conn.execute("SELECT id FROM runs WHERE tenant_id = %s AND project_id = %s AND purged_at IS NULL AND id::text LIKE %s LIMIT 2", (self.tenant_id, self.project_id, start + "%")).fetchall()
        else:
            rows = conn.execute("SELECT v.id FROM dataset_versions v JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id"
                                " WHERE v.tenant_id = %s AND d.project_id = %s AND v.status <> 'deleted' AND v.id::text LIKE %s LIMIT 2", (self.tenant_id, self.project_id, start + "%")).fetchall()
        if len(rows) != 1:
            raise LunaError(ErrorCode.NOT_FOUND, f"There is no {reference} in this project. Use list_data to see what there is.")
        return kind, str(rows[0]["id"])

    def used(self, source: Source, dataset_version_id: UUID | str | None = None) -> None:
        with tx() as conn:
            conversations.add_source(conn, self.message_id, source, dataset_version_id)

    def categories(self, values: Sequence[Any], dataset_version_id: UUID | str, *, private: bool = True, restricted: bool = False) -> dict[Any, str]:
        """How each category is written for the model: a stand-in, unless the admin and this person's access allow the word."""
        wanted = [v for v in dict.fromkeys(values) if v is not None]
        with tx() as conn:
            names = conversations.stand_ins(conn, self.conversation_id, dataset_version_id, [str(v) for v in wanted], restricted=restricted)
        self._words = None  # there are new words to know
        return {v: str(v) if self.may_share and not private else names[str(v)] for v in wanted}

    @property
    def may_share(self) -> bool:
        """Whether a category that is not private may be sent as it is."""
        return self.share_categories and self.principal.can_access_raw

    def asked(self, values: Sequence[Any], dataset_version_id: UUID | str) -> None:
        """Categories named in a question that matched rows. A note must not repeat them either."""
        with tx() as conn:
            known = set(conversations.words_behind(conn, self.conversation_id).values())
            if names := [v for v in dict.fromkeys(values) if isinstance(v, str) and v not in known]:  # which column is private is not known here, so new ones count as private
                conversations.stand_ins(conn, self.conversation_id, dataset_version_id, names, restricted=self.principal.can_access_raw)

    def words(self, value: Any) -> Any:
        """The real category behind a stand-in the model repeated."""
        if self._words is None:
            with tx() as conn:
                self._words = conversations.words_behind(conn, self.conversation_id, raw_access=self.principal.can_access_raw)
        return conversations.put_words_back(value, self._words)


@dataclass(frozen=True)
class Ability:
    """`run` returns what the model may see. `saying` is the step the person sees, in plain words."""

    name: str
    description: str
    form: type[Strict]
    run: Callable[[Context, Any], dict[str, Any]]
    saying: Callable[[Context, Any], str]
    roles: tuple[Role, ...] = EVERYONE
    available: Callable[[Context], bool] = lambda _context: True


ABILITIES: dict[str, Ability] = {}


def register(ability: Ability) -> None:
    if ability.name in ABILITIES:
        raise ValueError(f"{ability.name} is already registered")
    ABILITIES[ability.name] = ability


def offered(context: Context) -> list[Ability]:
    return [a for a in ABILITIES.values() if context.principal.role in a.roles and a.available(context)]


def _compact(schema: Any) -> Any:
    """Drop titles and defaults that only cost tokens."""
    if isinstance(schema, dict):
        return {k: _compact(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str)) and k != "default"}
    return [_compact(v) for v in schema] if isinstance(schema, list) else schema


def _inline(schema: Any, defs: dict[str, Any]) -> Any:
    """Small models and some servers do not follow $ref."""
    if isinstance(schema, dict):
        if "$ref" in schema:
            return _inline(defs[schema["$ref"].rsplit("/", 1)[-1]] | {k: v for k, v in schema.items() if k != "$ref"}, defs)
        options = [o for o in schema.get("anyOf", []) if o != {"type": "null"}]
        if len(options) == 1:  # an optional value: leaving it out says the same
            return _inline(options[0] | {k: v for k, v in schema.items() if k != "anyOf"}, defs)
        return {k: _inline(options if k == "anyOf" else v, defs) for k, v in schema.items() if k != "$defs"}
    return [_inline(v, defs) for v in schema] if isinstance(schema, list) else schema


def declaration(ability: Ability) -> dict[str, Any]:
    schema = ability.form.model_json_schema()
    return {"name": ability.name, "description": ability.description, "parameters": _compact(_inline(schema, schema.get("$defs", {})))}


def parse(ability: Ability, arguments: dict[str, Any]) -> BaseModel:
    try:
        return ability.form.model_validate({k: v for k, v in arguments.items() if v is not None})
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'form'}: {e['msg']}" for e in exc.errors(include_input=False, include_url=False, include_context=False)[:4])
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"The form is not complete. {problems}") from None
