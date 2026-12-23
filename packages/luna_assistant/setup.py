"""What an admin needs while connecting a model: the provider's own list of models, and a real test."""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import suppress
from typing import Any

from google.adk.tools import BaseTool
from psycopg.types.json import Jsonb

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, audit, tx
from luna_platform.modelkey import unseal
from luna_platform.models import connection_row, model_name, record_usage
from luna_platform.runs import tenant_policy

from .providers import connect, explain
from .turn import Loop, Metered, Requested

TEST_SECONDS, LIST_SECONDS, TEST_TOKENS = 300, 60, 2_048
LOOK_UP = {"name": "look_up_code", "description": "Look up the code that belongs to a word.",
           "parameters": {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}}


def _load(request: Row) -> tuple[Row, Any]:
    with tx() as conn:
        row = connection_row(conn, request["tenant_id"])
        if row is None or row["revision"] != request["payload"]["revision"]:
            raise LunaError(ErrorCode.CONFLICT, "The model connection was changed meanwhile. Try again.")
        return row, tenant_policy(conn, request["tenant_id"])


async def list_models(request: Row) -> Row:
    row, policy = await asyncio.to_thread(_load, request)
    link = connect(row, key := unseal(row), policy)
    try:
        async with asyncio.timeout(LIST_SECONDS):
            return {"models": await link.models()}
    except Exception as exc:
        problem, said = explain(exc, key)
        return {"models": None, "problem": problem.message, "detail": said}
    finally:
        await link.close()


async def test(request: Row) -> Row:
    """Ask the model to use a tool and repeat what it returned. The code is random, so it cannot be guessed."""
    row, policy = await asyncio.to_thread(_load, request)
    code, used, spoken, tokens = f"{secrets.randbelow(9000) + 1000}", [], [], [0, 0]
    started, problem, said = time.monotonic(), None, None

    async def look_up(_name: str, arguments: Row) -> Row:
        used.append(str(arguments.get("word", "")).strip().casefold())
        return {"code": code}

    async def allowed() -> None:
        return None

    async def record(sent: int, made: int, estimated: bool) -> None:
        tokens[0] += sent
        tokens[1] += made

        def save() -> None:
            with tx() as conn:
                record_usage(conn, request["tenant_id"], request["user_id"], "test", request["id"], model_name(row), sent, made, estimated)

        await asyncio.to_thread(save)

    async def say(text: str) -> None:
        spoken.append(text)

    link, key, loop = None, None, Loop()
    tools: list[BaseTool] = [Requested(LOOK_UP, look_up)]
    try:
        key = unseal(row)
        link = connect(row, key, policy)
        model = Metered(model=row["model"] or "", inner=link.model(), allowed=allowed, record=record, say=say, halted=loop.halted)
        async with asyncio.timeout(TEST_SECONDS):
            await loop.run(model, "You are being tested. Use the tool, then answer with the code it returned.", tools, link.config(TEST_TOKENS), [], "Look up the code for the word river. What is it?", 4)
        if "river" not in used:
            problem = "The model answered, but it did not use the tool it was given. Luna needs a model that can use tools."
        elif code not in "".join(spoken):
            problem = "The model used the tool, but did not pass on what it returned. Luna needs a model that does this reliably."
    except Exception as exc:
        error, said = explain(exc, key)
        problem = error.message
    finally:
        if link:
            with suppress(Exception):
                await link.close()
    result = {"passed": problem is None, "problem": problem, "detail": said, "used_tool": "river" in used, "seconds": round(time.monotonic() - started, 1), "tokens": sum(tokens), "model": row["model"]}

    def save() -> None:
        with tx() as conn:
            conn.execute("UPDATE model_connections SET tested_revision = CASE WHEN %s THEN revision END, enabled = enabled AND %s, test_result = %s, tested_at = now()"
                         " WHERE tenant_id = %s AND revision = %s", (result["passed"], result["passed"], Jsonb(result), request["tenant_id"], row["revision"]))
            audit(conn, request["tenant_id"], request["user_id"], "model.test", "model_connection", request["tenant_id"], {"passed": result["passed"], "model": row["model"]})

    await asyncio.to_thread(save)
    return result
