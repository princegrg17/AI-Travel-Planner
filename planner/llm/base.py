"""The one interface agents see. Two providers sit behind it — and it does not
pretend they are the same thing.

Claude does tool use; the only Gemini agent is Review, which has no tools. So
`tools=None` is not a degenerate case for Gemini, it is the *only* case, and
`GeminiLLM` says so by raising if it's handed any. A leaky-but-honest interface
beats a tidy one that lies (implementation plan, Phase 3).

What *is* shared: every call returns a validated Pydantic instance or raises. There
is no third outcome — no half-populated object, no `None` for the caller to forget
to check. And every call records what it cost, because the revision loop is where
spend runs away (§9) and you cannot see that without a baseline.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from planner.llm.quota import QuotaExhausted

log = logging.getLogger("planner.llm")

TIMEOUT_S = 120.0
#: Research is the agent that sets this number: it searches the corpus once per city per
#: kind (see/do/eat…), so three cities is legitimately a dozen-odd searches even when it
#: batches them into parallel calls. Below ~16 it gets cut off mid-research and returns a
#: thinner plan than the corpus supports — a cap that silently degrades the work rather
#: than catching a runaway. Above it, a loop is stuck rather than thinking.
MAX_TOOL_STEPS = 16

# USD per million tokens (input, output). Approximate and dated — this exists to make
# the revision loop's cost *visible*, not to bill anyone.
PRICING: dict[str, tuple[float, float]] = {
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5": (3.00, 15.00),
    "gemini-3.1-pro-preview": (2.00, 12.00),
}


class LLMError(RuntimeError):
    """A provider call failed after its retry."""


class LLMResponseError(LLMError):
    """The provider answered, but not with something that validates against the schema.

    Deliberately a hard error. A garbage response must raise — returning a
    half-populated object would push the failure downstream, where it looks like a
    bug in whichever agent touched it next.
    """


@dataclass
class Tool:
    """A tool Claude may call. `run` is plain Python — the corpus, not an API."""

    name: str
    description: str
    input_schema: dict[str, Any]
    run: Callable[..., Any]


@dataclass
class ServerTool:
    """A tool the *provider* runs, not us — Claude's web search (`tools/web.py`).

    It has no `run`, because there is nothing here to run: Anthropic executes the search
    inside the same request and hands the model the results. So the spec is passed through
    verbatim rather than translated, and the tool loop below never sees a call for it.
    """

    spec: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.spec.get("name", ""))


#: Prompt-cache multipliers on the input rate. A cache *read* costs a tenth of a fresh
#: input token; a cache *write* costs a quarter more than one. Two calls against the same
#: prefix therefore already pay for themselves (1.25 + 0.1 < 2), which is the whole reason
#: the tool loop is worth caching: it re-sends its entire history on every single turn.
CACHE_READ_MULTIPLIER = 0.1
CACHE_WRITE_MULTIPLIER = 1.25


@dataclass
class Usage:
    """Per-call accounting, accumulated per adapter instance."""

    model: str = ""
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    #: Tokens written to the cache (billed at 1.25x) and served from it (0.1x). Tracked
    #: separately because a run that reports 300k input tokens at full price and one that
    #: reports 300k *cached* tokens differ by ~10x in cost and by nothing else.
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    latency_s: float = 0.0
    tool_calls: int = 0

    @property
    def cost_usd(self) -> float:
        in_rate, out_rate = PRICING.get(self.model, (0.0, 0.0))
        return (
            self.input_tokens * in_rate
            + self.cache_write_tokens * in_rate * CACHE_WRITE_MULTIPLIER
            + self.cache_read_tokens * in_rate * CACHE_READ_MULTIPLIER
            + self.output_tokens * out_rate
        ) / 1e6

    @property
    def cache_hit_rate(self) -> float:
        """Of everything the prompt contained, how much was served from cache.

        The tripwire on a silent invalidator: this should climb to ~90% across a tool loop,
        and a run where it sits at zero means something in the prefix changes every turn.
        """
        prompt = self.input_tokens + self.cache_write_tokens + self.cache_read_tokens
        return self.cache_read_tokens / prompt if prompt else 0.0

    def record(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        latency_s: float,
        cache_write_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_write_tokens += cache_write_tokens
        self.cache_read_tokens += cache_read_tokens
        self.latency_s += latency_s

    def __str__(self) -> str:
        return (
            f"{self.model} calls={self.calls} tools={self.tool_calls} "
            f"in={self.input_tokens} out={self.output_tokens} "
            f"cache(w={self.cache_write_tokens} r={self.cache_read_tokens} "
            f"{self.cache_hit_rate:.0%} hit) "
            f"{self.latency_s:.1f}s ${self.cost_usd:.4f}"
        )


class LLM(Protocol):
    """`schema` is the contract; the return value is an instance of it, or an exception."""

    model: str
    usage: Usage

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        tools: list[Tool | ServerTool] | None = None,
    ) -> BaseModel: ...


@dataclass
class _Retry:
    """One retry, on transient failures only.

    A 400 (bad schema, oversized prompt) will fail identically the second time, so
    retrying it just doubles the latency of a bug. Retry the things that are actually
    about the network: timeouts, 429s, 5xx.
    """

    transient: tuple[type[Exception], ...] = field(default_factory=tuple)

    def __call__(self, fn: Callable[[], Any], *, what: str) -> Any:
        try:
            return fn()
        except self.transient as exc:
            log.warning("%s: transient %s, retrying once", what, type(exc).__name__)
            time.sleep(1.0)
            try:
                return fn()
            except Exception as exc2:  # noqa: BLE001 — normalized at the boundary
                raise LLMError(f"{what} failed after one retry: {exc2}") from exc2
        except (LLMError, QuotaExhausted):
            # QuotaExhausted is not a call failure and there is nothing to retry — the
            # day's requests are simply gone. It must reach agents/review.py with its
            # type intact, so it can become a caveat rather than a crash.
            raise
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"{what} failed: {exc}") from exc
