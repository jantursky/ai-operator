"""Records model, embedding and tool calls made while handling a ticket, and prices them."""

import re
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

Span = dict[str, Any]

_spans: ContextVar[list[Span] | None] = ContextVar("aiop_spans", default=None)

# USD per 1M tokens: (input, cached input, output). Checked 2026-12-16. The embedding price
# is from OpenAI's model page, the chat prices partly from third-party price trackers.
PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "text-embedding-3-small": (0.02, 0.02, 0.0),
}


@contextmanager
def recording() -> Iterator[list[Span]]:
    """Collect the spans of everything that runs inside, including child tasks."""
    spans: list[Span] = []
    token = _spans.set(spans)
    try:
        yield spans
    finally:
        _spans.reset(token)


@contextmanager
def span(kind: str, name: str, model: str | None = None) -> Iterator[Span]:
    """Time one call. The caller may add token counts to the yielded dict."""
    record: Span = {"kind": kind, "name": name}
    if model:
        record["model"] = model
    started = time.perf_counter()
    try:
        yield record
    except BaseException as e:
        record["error"] = type(e).__name__
        raise
    finally:
        record["duration_ms"] = round((time.perf_counter() - started) * 1000)
        spans = _spans.get()
        if spans is not None:
            spans.append(record)


def cost_usd(record: Span) -> float | None:
    """Price of one span. None if it used a model we have no price for."""
    if record["kind"] == "tool" or ("error" in record and "input_tokens" not in record):
        return 0.0
    model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", record.get("model", ""))
    price = PRICES.get(model)
    if price is None or "input_tokens" not in record:
        return None
    cached = record.get("cached_tokens", 0)
    fresh = record["input_tokens"] - cached
    return (fresh * price[0] + cached * price[1] + record.get("output_tokens", 0) * price[2]) / 1e6


def summarize(spans: Sequence[Span]) -> dict[str, Any]:
    costs = [cost_usd(s) for s in spans]
    return {
        "input_tokens": sum(s.get("input_tokens", 0) for s in spans),
        "output_tokens": sum(s.get("output_tokens", 0) for s in spans),
        "cost_usd": None if None in costs else sum(costs),
    }
