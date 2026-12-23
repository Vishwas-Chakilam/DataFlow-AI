"""The real client libraries against servers that speak each provider's format. The hosted providers themselves were not called."""

from __future__ import annotations

import json
from typing import Any

import pytest

from luna_assistant import egress, providers
from luna_assistant.setup import LOOK_UP
from luna_assistant.turn import Halt, Loop, Metered, Requested, Thoughts
from luna_domain.contracts import Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.addresses import Address

from .stub_providers import CODE, Stub

KEY = "sk-test-abcdefgh"
KINDS = {"anthropic": "anthropic", "openai": "openai", "gemini": "gemini", "azure": "openai", "compatible": "openai"}


@pytest.fixture
def reach(monkeypatch):
    """Points one provider at a server on this computer, which the product itself always refuses."""
    stubs = []

    def make(provider: str, status: int = 200, effort: str | None = None) -> tuple[Stub, Any]:
        stub = Stub(KINDS[provider], status)
        stubs.append(stub)
        path = {"openai": "/v1", "azure": "/openai/v1", "compatible": "/v1"}.get(provider, "")
        monkeypatch.setattr(providers, "parse", lambda *_: Address(f"http://model.test:{stub.port}{path}", "model.test", stub.port, False))
        monkeypatch.setattr(egress, "check", lambda *_a, **_k: "127.0.0.1")
        row = {"provider": provider, "address": "", "model": "chat-a", "effort": effort, "private_approved": True}
        return stub, providers.connect(row, KEY, Policy())

    yield make
    for stub in stubs:
        stub.close()


async def converse(link: Any) -> tuple[str, list[str], list[tuple[int, int, bool]]]:
    spoken, used, spent, loop = [], [], [], Loop()

    async def look_up(_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        used.append(arguments["word"])
        return {"code": CODE}

    async def allowed() -> None:
        return None

    async def record(*usage: Any) -> None:
        spent.append(usage)

    async def say(text: str) -> None:
        spoken.append(text)

    model = Metered(model="chat-a", inner=link.model(), allowed=allowed, record=record, say=say, halted=loop.halted)
    try:
        await loop.run(model, "Use the tool.", [Requested(LOOK_UP, look_up)], link.config(500), [], "Look up river.", 4)
    finally:
        await link.close()
    return "".join(spoken), used, spent


@pytest.mark.parametrize("provider", list(KINDS))
async def test_every_provider_streams_uses_a_tool_and_reports_its_use(reach, provider):
    stub, link = reach(provider)
    text, used, spent = await converse(link)
    assert text == f"The code is {CODE}." and used == ["river"]
    assert len(spent) == 2 and all(sent >= 11 and made >= 5 and estimated is False for sent, made, estimated in spent)
    posts = [s for s in stub.seen if s["body"]]
    assert len(posts) == 2 and all(p["headers"]["host"].startswith("model.test") for p in posts)
    sent_key = {"anthropic": posts[0]["headers"].get("x-api-key"), "gemini": posts[0]["headers"].get("x-goog-api-key")}.get(provider, posts[0]["headers"].get("authorization", "").removeprefix("Bearer "))
    assert sent_key == KEY and KEY not in json.dumps([p["body"] for p in posts]) and KEY not in posts[0]["path"]
    if provider in ("openai", "azure"):
        assert posts[0]["body"]["max_completion_tokens"] == 500 and "max_tokens" not in posts[0]["body"]
    if provider == "compatible":
        assert posts[0]["body"]["max_tokens"] == 500 and posts[0]["body"]["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("provider", list(KINDS))
async def test_models_come_from_the_provider(reach, provider):
    _, link = reach(provider)
    assert await link.models() == (None if provider == "azure" else ["chat-a", "chat-b"])
    await link.close()


@pytest.mark.parametrize("effort", ["none", "low", "high"])
@pytest.mark.parametrize("provider", ["openai", "compatible"])
async def test_the_thinking_level_is_passed_on(reach, provider, effort):
    stub, link = reach(provider, effort=effort)
    await converse(link)
    assert stub.seen[0]["body"]["reasoning_effort"] == effort


@pytest.mark.parametrize(("status", "code", "words"), [(401, ErrorCode.CONFLICT, "refused the API key"), (404, ErrorCode.NOT_FOUND, "does not know this model"), (400, ErrorCode.VALIDATION_FAILED, "could not accept")])
@pytest.mark.parametrize("provider", list(KINDS))
async def test_refusals_are_explained_and_never_repeat_the_key(reach, provider, status, code, words):
    _, link = reach(provider, status)
    with pytest.raises(Exception) as refused:
        await converse(link)
    problem, said = providers.explain(refused.value, KEY)
    assert problem.code is code and words in problem.message and KEY not in (said or "") + problem.message


async def test_a_redirect_is_not_followed(reach):
    stub, link = reach("compatible", 302)
    with pytest.raises(Exception):  # noqa: B017  any failure is right, as long as nothing else is reached
        await converse(link)
    assert len(stub.seen) == 1


def test_a_thought_split_over_pieces_is_left_out():
    for size in range(1, 9):
        thoughts, text = Thoughts(), "Before <think>secret < b</think>after <b>"
        out = "".join(thoughts.pass_on(text[i:i + size]) for i in range(0, len(text), size)) + thoughts.pass_on("", last=True)
        assert out == "Before after <b>", size


def test_an_explained_problem_is_kept():
    inner = LunaError(ErrorCode.POLICY_DENIED, "Not allowed.")
    wrapped = RuntimeError("wrapped")
    wrapped.__cause__ = inner
    assert providers.explain(wrapped)[0] is inner
    assert Halt("failed", inner).error is inner


@pytest.mark.parametrize(("provider", "found"), [("anthropic", lambda b: b["output_config"]["effort"]), ("gemini", lambda b: b["generationConfig"]["thinkingConfig"]["thinking_level"].lower())])
async def test_the_other_formats_name_the_thinking_level_in_their_own_way(reach, provider, found):
    stub, link = reach(provider, effort="medium")
    await converse(link)
    assert found(stub.seen[0]["body"]) == "medium"
