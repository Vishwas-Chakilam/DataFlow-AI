"""The organization's language model: what an admin set up, whether it may be used now, and what it has used."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from luna_domain.errors import ErrorCode, LunaError

from .db import Row

Id = UUID | str


def connection_row(conn: Any, tenant_id: Id) -> Row | None:
    return conn.execute("SELECT * FROM model_connections WHERE tenant_id = %s", (tenant_id,)).fetchone()


def model_name(row: Row) -> str:
    return f"{row['provider']}:{row['model']}"


@dataclass(frozen=True)
class Spent:
    questions_today: int
    tokens_this_month: int


def spent(conn: Any, tenant_id: Id, user_id: Id | None) -> Spent:
    """Questions are counted for one person and tokens for the whole organization, both in UTC."""
    questions = conn.execute(
        "SELECT count(DISTINCT request_id) AS n FROM model_usage WHERE tenant_id = %s AND user_id = %s AND purpose = 'answer'"
        " AND created_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'", (tenant_id, user_id)).fetchone()["n"] if user_id else 0
    tokens = conn.execute("SELECT coalesce(sum(input_tokens::bigint + output_tokens), 0) AS n FROM model_usage WHERE tenant_id = %s"
                          " AND created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'", (tenant_id,)).fetchone()["n"]
    return Spent(questions, int(tokens))


def record_usage(conn: Any, tenant_id: Id, user_id: Id | None, purpose: str, request_id: Id, model: str, input_tokens: int, output_tokens: int, estimated: bool) -> None:
    conn.execute("INSERT INTO model_usage (tenant_id, user_id, purpose, request_id, model, input_tokens, output_tokens, estimated) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, user_id, purpose, request_id, model, input_tokens, output_tokens, estimated))


def usable(conn: Any, tenant_id: Id, user_id: Id | None = None) -> Row:
    """The connection, when it is switched on and within budget. Otherwise says why not."""
    row = connection_row(conn, tenant_id)
    if row is None or not row["enabled"]:
        raise LunaError(ErrorCode.CONFLICT, "No language model is connected yet. An admin can connect one in Settings, under Model.")
    used = spent(conn, tenant_id, user_id)
    if user_id and used.questions_today >= row["daily_questions"]:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"You have asked {used.questions_today} questions today, which is the limit your admin set. You can ask again tomorrow.")
    if used.tokens_this_month >= row["monthly_tokens"]:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Your organization has used this month's budget for the language model. An admin can raise it in Settings, under Model.")
    return row
