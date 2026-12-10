"""
Backwards-compatible helpers on top of app.llm.gateway.

`generate_explanation` and `generate_explanation_stream` keep their old signatures so
orchestrator/runner.py and services/insight_service.py need no changes. All HTTP, retry,
error and observability logic now lives in app/llm/gateway.py: new code should call
`gateway.chat()` directly.

Error behaviour: failures raise LLMError subclasses (see gateway.py). A missing API key is
an LLMConfigError, which is still a ValueError as before. Everything is an Exception, so
existing `except Exception` handlers keep working.
"""

from __future__ import annotations

from typing import AsyncIterator

from app.llm.gateway import DEFAULT_MODEL, GROQ_BASE_URL, chat, chat_stream  # noqa: F401  (GROQ_BASE_URL re-exported)

# The insight pipeline writes longer text than the plan explanations, so it keeps the
# generous limits it always had.
_INSIGHT_TEMPERATURE = 0.7
_INSIGHT_MAX_TOKENS = 1000
_INSIGHT_TIMEOUT_S = 120.0


async def generate_explanation(prompt: str, model: str = DEFAULT_MODEL, prompt_version: str | None = None) -> str:
    """Generate an insight explanation from a single user prompt and return the text."""
    result = await chat(
        [{"role": "user", "content": prompt}],
        model=model,
        temperature=_INSIGHT_TEMPERATURE,
        max_tokens=_INSIGHT_MAX_TOKENS,
        timeout_s=_INSIGHT_TIMEOUT_S,
        node="insight_explanation",
        prompt_version=prompt_version,
    )
    return result.text


async def generate_explanation_stream(
    prompt: str,
    model: str = DEFAULT_MODEL,
) -> AsyncIterator[str]:
    """
    Stream an explanation, yielding text chunks as they arrive.

    Usage:
        async for chunk in generate_explanation_stream(prompt):
            print(chunk, end="", flush=True)
    """
    async for chunk in chat_stream(
        [{"role": "user", "content": prompt}],
        model=model,
        temperature=_INSIGHT_TEMPERATURE,
        max_tokens=_INSIGHT_MAX_TOKENS,
        timeout_s=_INSIGHT_TIMEOUT_S,
        node="insight_explanation_stream",
    ):
        yield chunk
