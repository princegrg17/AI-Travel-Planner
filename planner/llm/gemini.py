"""Gemini adapter: structured output via `response_schema`. No tool loop.

The only Gemini agent is Review, and Review has no tools — it gets `(raw_request,
itinerary_json)` and nothing else, on purpose (architecture.md §4). So this adapter
does not implement tool use, and it *refuses* tools rather than quietly ignoring
them: a silently-dropped tool list would look like a critic that consulted the corpus
when it never did. Don't build what you don't need.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from planner.config import GEMINI_QUOTA_STATE, GEMINI_RPD, GEMINI_RPM, GEMINI_TPM
from planner.llm.base import TIMEOUT_S, LLMError, LLMResponseError, Tool, Usage, _Retry
from planner.llm.quota import Quota
from planner.llm.schema import to_gemini_response_schema

log = logging.getLogger("planner.llm.gemini")


class GeminiLLM:
    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        client: Any = None,
        max_tokens: int = 8192,
        quota: Quota | None = None,
    ) -> None:
        from google import genai
        from google.genai import errors

        self.model = model
        self.max_tokens = max_tokens
        self._client = client or genai.Client(api_key=api_key)
        self.usage = Usage(model=model)
        self._retry = _Retry(transient=(errors.ServerError, errors.APIError, TimeoutError))
        # 5 RPM / 250K TPM / 20 RPD. Enforced here rather than discovered as a 429:
        # the retry above would burn a second request out of a 20-request day to learn
        # what we already knew.
        self.quota = (
            quota
            if quota is not None
            else Quota(
                rpm=GEMINI_RPM,
                tpm=GEMINI_TPM,
                rpd=GEMINI_RPD,
                state_path=GEMINI_QUOTA_STATE,
            )
        )

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        tools: list[Tool] | None = None,
    ) -> BaseModel:
        if tools:
            raise LLMError(
                "GeminiLLM does not do tool use — the only Gemini agent is Review, "
                "which is deliberately tool-less. Pass tools=None."
            )
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=self.max_tokens,
            response_mime_type="application/json",
            response_schema=to_gemini_response_schema(schema),
            http_options=types.HttpOptions(timeout=int(TIMEOUT_S * 1000)),
        )

        # ~4 chars/token, plus whatever we let it write back. Deliberately generous:
        # under-estimating the TPM window is how you find the limit the expensive way.
        estimate = (len(system) + len(user)) // 4 + self.max_tokens

        def once() -> Any:
            self.quota.acquire(estimate)  # blocks on RPM/TPM; raises QuotaExhausted on RPD
            start = time.perf_counter()
            response = self._client.models.generate_content(
                model=self.model, contents=user, config=config
            )
            meta = getattr(response, "usage_metadata", None)
            in_tok = getattr(meta, "prompt_token_count", 0) or 0
            out_tok = getattr(meta, "candidates_token_count", 0) or 0
            self.quota.record(in_tok + out_tok)
            self.usage.record(
                input_tokens=in_tok,
                output_tokens=out_tok,
                latency_s=time.perf_counter() - start,
            )
            log.info("%s (gemini quota: %d/day left)", self.usage, self.quota.remaining_today)
            return response

        response = self._retry(once, what=f"{self.model} generate_content")

        text = (getattr(response, "text", None) or "").strip()
        if not text:
            # Empty is usually a safety block or a max_tokens truncation. Either way it
            # is a failure, and for Review a failure must never read as a pass —
            # agents/review.py catches this and falls back to mechanical checks only.
            raise LLMResponseError(f"{self.model} returned no text (blocked or truncated?)")
        try:
            return schema.model_validate_json(text)
        except ValidationError as exc:
            raise LLMResponseError(
                f"{self.model} returned a {schema.__name__} that does not validate: {exc}\n"
                f"Raw: {text[:500]}"
            ) from exc
