import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from app.config import Settings
from app.presign import model
from pydantic import SecretStr


async def slow(llm: Any, feedback: str) -> str:
    await asyncio.sleep(5)
    return "late"


async def broken(llm: Any, feedback: str) -> str:
    raise RuntimeError("secret from the provider")


async def good(llm: Any, feedback: str) -> str:
    return "answer"


@pytest.mark.parametrize(
    ("ask", "answer", "reason"),
    [
        (slow, None, "did not answer in time"),
        (broken, None, "the model step failed"),
        (good, "answer", ""),
    ],
)
async def test_model_client_is_closed_however_the_call_ends(
    monkeypatch: pytest.MonkeyPatch, ask: Any, answer: str | None, reason: str
) -> None:
    closed: list[bool] = []

    async def aclose() -> None:
        closed.append(True)

    monkeypatch.setattr(model, "model_client", lambda _: SimpleNamespace(aclose=aclose))
    settings = Settings(
        _env_file=None, llm_provider="openrouter", openrouter_api_key=SecretStr("test")
    )
    got, _, why = await model.ask_model(ask, settings, None, 0.05, "rejected")
    assert got == answer and reason in why and "secret" not in why
    assert closed == [True]
