"""Thin Claude client used by every agent.

Handles:
  - Model selection via config (strategic = Opus for CMO, execution = Sonnet for everyone else)
  - Prompt caching on the system prompt (cuts cost ~90% on repeated calls)
  - Light retry on transient errors
  - Usage + cost accounting in one place
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

import anthropic
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from shared.config import get_config


# Per-million-token prices (USD). Keep in sync with Anthropic's pricing page.
# Falls back to the execution model's prices for unknown models.
_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5":        (15.00, 75.00),
    "claude-opus-4-8":        (15.00, 75.00),
    "claude-opus-4-7":        (15.00, 75.00),
    "claude-sonnet-5-5":       (3.00, 15.00),
    "claude-sonnet-4-6":       (3.00, 15.00),
    "claude-haiku-5-5":        (1.00,  5.00),
    "claude-haiku-4-5":        (1.00,  5.00),
}


@dataclass
class ClaudeResult:
    text: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float
    model: str
    raw: Any


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=get_config().claude_api_key)


def _price_for(model: str) -> tuple[float, float]:
    if model in _PRICES:
        return _PRICES[model]
    # unknown/new model: default to Sonnet-tier pricing to be safe
    return (3.00, 15.00)


def _estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
) -> float:
    input_per_m, output_per_m = _price_for(model)
    # Cache reads are 10% of normal input price; cache writes are 125% of normal input.
    cost = (
        input_tokens * input_per_m
        + cache_read_tokens * input_per_m * 0.10
        + cache_creation_tokens * input_per_m * 1.25
        + output_tokens * output_per_m
    ) / 1_000_000
    return round(cost, 6)


@retry(
    retry=retry_if_exception_type(
        (anthropic.APITimeoutError, anthropic.RateLimitError, anthropic.APIStatusError)
    ),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=2, min=2, max=30),
    reraise=True,
)
def call(
    *,
    model: str | None = None,
    system: str,
    messages: list[dict[str, Any]],
    max_tokens: int = 4096,
    temperature: float = 0.3,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: dict[str, Any] | None = None,
    cache_system: bool = True,
) -> ClaudeResult:
    """One-shot Claude call with prompt caching on the system prompt."""
    cfg = get_config()
    model = model or cfg.claude_model_execution

    # Enable prompt caching on the system prompt.
    system_blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": system,
            **({"cache_control": {"type": "ephemeral"}} if cache_system else {}),
        }
    ]

    kwargs: dict[str, Any] = dict(
        model=model,
        max_tokens=max_tokens,
        system=system_blocks,
        messages=messages,
    )
    if tools:
        kwargs["tools"] = tools
    if tool_choice:
        kwargs["tool_choice"] = tool_choice

    # `temperature` isn't supported by every SDK/model combination; try with it,
    # fall back without it if the SDK rejects the kwarg.
    try:
        resp = _client().messages.create(temperature=temperature, **kwargs)
    except TypeError as e:
        if "temperature" in str(e):
            resp = _client().messages.create(**kwargs)
        else:
            raise

    # Flatten text content blocks
    text_parts: list[str] = []
    for block in resp.content:
        if getattr(block, "type", None) == "text":
            text_parts.append(block.text)
    text = "".join(text_parts).strip()

    u = resp.usage
    input_tokens = u.input_tokens or 0
    output_tokens = u.output_tokens or 0
    cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
    cache_create = getattr(u, "cache_creation_input_tokens", 0) or 0

    return ClaudeResult(
        text=text,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_creation_tokens=cache_create,
        cost_usd=_estimate_cost(model, input_tokens, output_tokens, cache_read, cache_create),
        model=model,
        raw=resp,
    )
