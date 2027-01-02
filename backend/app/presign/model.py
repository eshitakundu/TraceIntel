"""Ask a model for one checked answer, with one repair. Loads NOOA, so only the model steps
(explain.py, reader.py) import it."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.agents.service import describe_failure, is_format_failure, model_client
from app.agents.validation import SelectionRejected
from app.config import Settings


async def ask_model[T](
    ask: Callable[[Any, str], Awaitable[T]],
    settings: Settings | None,
    llm: Any,
    seconds: float,
    rejected: str,
) -> tuple[T | None, str | None, str]:
    """The answer and the model's name, or None and why there is no answer.

    `ask(llm, feedback)` raises SelectionRejected when the answer fails its check; the
    problems go back to the model once. `rejected` is the reason given after that.
    """
    settings = settings or Settings()
    owned = llm is None and bool(settings.llm_api_key)
    if owned:
        try:
            llm = model_client(settings)
        except Exception as exc:
            return None, None, describe_failure(exc)
    if llm is None:
        return None, None, "No model configured."
    reason = feedback = ""
    try:
        for _ in (1, 2):
            try:
                async with asyncio.timeout(seconds):
                    answer = await ask(llm, feedback)
                return answer, settings.llm_model or getattr(llm, "model", None), ""
            except SelectionRejected as exc:
                feedback = "; ".join(exc.problems)
                reason = rejected
            except Exception as exc:
                reason = describe_failure(exc)
                if not is_format_failure(exc):
                    break
                feedback = "Return only a valid JSON object for the required schema."
        return None, None, reason
    finally:
        if owned:
            await llm.aclose()
