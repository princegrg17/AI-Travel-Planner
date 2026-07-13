"""Claude adapter: structured output via a forced tool call, plus the tool loop.

Anthropic has no `response_schema`. The way to make Claude emit a typed object is to
hand it a tool whose `input_schema` *is* the Pydantic model and force it to call that
tool. So the same mechanism carries both jobs here — the agent's real tools (corpus
lookups) and the final answer — and the loop ends when the model reaches for the
answer tool rather than another corpus query.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from planner.llm.base import (
    MAX_TOOL_STEPS,
    TIMEOUT_S,
    LLMError,
    LLMResponseError,
    ServerTool,
    Tool,
    Usage,
    _Retry,
)
from planner.llm.schema import to_anthropic_tool

log = logging.getLogger("planner.llm.claude")

#: The tool Claude calls to *finish*. Named distinctly so it can never collide with a
#: corpus tool, and so the loop can recognise the answer without guessing.
ANSWER_TOOL = "submit_answer"

#: A prompt-cache breakpoint. Everything *before* it in the rendered prompt is cached, and
#: a cache read costs a tenth of a fresh input token.
#:
#: This is the fix for the phase 7/9 cost problem, and the problem is structural rather than
#: careless: a tool loop re-sends its entire history on every turn, so a fat `find_listings`
#: payload from turn 2 is paid for again on turns 3..16. Research legitimately makes ~35 tool
#: calls, which is how a single agent reached ~280k input tokens and a canonical run reached
#: $2.25. Trimming the payloads (phase 7) attacked the size; this attacks the *repetition*,
#: which is the part that actually multiplies.
_EPHEMERAL = {"type": "ephemeral"}


class ClaudeLLM:
    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        client: Any = None,
        max_tokens: int = 8192,
    ) -> None:
        import anthropic

        self.model = model
        self.max_tokens = max_tokens
        self._client = client or anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT_S)
        self.usage = Usage(model=model)
        self._retry = _Retry(
            transient=(
                anthropic.APIConnectionError,
                anthropic.APITimeoutError,
                anthropic.RateLimitError,
                anthropic.InternalServerError,
            )
        )

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        tools: list[Tool | ServerTool] | None = None,
    ) -> BaseModel:
        tools = tools or []
        by_name = {t.name: t for t in tools if isinstance(t, Tool)}
        answer_tool = to_anthropic_tool(
            schema,
            name=ANSWER_TOOL,
            description=f"Submit the final answer as a {schema.__name__}. "
            "Call this exactly once, when you have everything you need.",
        )
        api_tools = [
            # A ServerTool is Anthropic's own (web search): it is executed inside the
            # request, so its spec goes over the wire untranslated and never comes back
            # here as a `tool_use` to run.
            t.spec
            if isinstance(t, ServerTool)
            else {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in tools
        ] + [answer_tool]

        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        repaired = False
        #: The tool result currently carrying the rolling cache breakpoint. It moves to the
        #: end of the conversation each turn, so turn N reads everything turns 1..N-1 wrote.
        cached: dict[str, Any] | None = None

        for step in range(MAX_TOOL_STEPS):
            # On the last turn, take away every option but answering. An agent that is
            # still searching when the budget runs out should hand over what it has and
            # let the caller judge whether it's enough — Research's own thin-material
            # check does exactly that. Dying at the ceiling instead just discards a dozen
            # good tool calls because the model was one search from done.
            last = step == MAX_TOOL_STEPS - 1
            response = self._call(
                system=system, messages=messages, tools=api_tools, force_answer=last
            )
            messages.append({"role": "assistant", "content": response.content})

            calls = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
            answer = next((b for b in calls if b.name == ANSWER_TOOL), None)
            if answer is not None:
                try:
                    return self._validate(schema, answer.input)
                except LLMResponseError as exc:
                    if repaired or last:
                        raise
                    # A schema violation is something the model can fix if it is told what
                    # it broke — live, this is one item in a list of nine missing a field,
                    # and raising discards the eight good ones over a sampling slip. One
                    # repair turn, then it is a real failure and stays one.
                    log.warning("invalid %s, asking for a repair: %s", schema.__name__, exc)
                    repaired = True
                    messages.append(
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": answer.id,
                                    "content": f"That did not validate: {exc}\n\n"
                                    f"Call `{ANSWER_TOOL}` again with every required field "
                                    "present. Keep the content identical; fix only the error.",
                                    "is_error": True,
                                }
                            ],
                        }
                    )
                    continue

            if getattr(response, "stop_reason", None) == "pause_turn":
                # A long-running server tool (web search) paused the turn mid-flight.
                # There is nothing for us to execute and nothing to correct — hand the
                # turn straight back, or we'd nudge the model out of its own search.
                continue

            if not calls:
                # No tool, no answer — Claude replied in prose. It has nothing else to
                # do here, so nudge it once rather than burning the whole loop.
                messages.append(
                    {
                        "role": "user",
                        "content": f"Use the `{ANSWER_TOOL}` tool to answer. Do not reply in prose.",
                    }
                )
                continue

            results = []
            for call in calls:
                self.usage.tool_calls += 1
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        **self._run_tool(by_name, call),
                    }
                )
            messages.append({"role": "user", "content": results})
            _move_breakpoint_to(results[-1], previous=cached)
            cached = results[-1]

        raise LLMError(
            f"{self.model} did not call `{ANSWER_TOOL}` within {MAX_TOOL_STEPS} steps"
        )

    # --- internals ----------------------------------------------------------

    def _call(
        self, *, system: str, messages: list[dict], tools: list[dict], force_answer: bool = False
    ) -> Any:
        # Force a tool: prose is never a valid outcome of an agent turn here. On the final
        # turn, force *the answer* specifically — see the loop above.
        tool_choice = (
            {"type": "tool", "name": ANSWER_TOOL} if force_answer else {"type": "any"}
        )

        def once() -> Any:
            start = time.perf_counter()
            response = self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                # Caching is a *prefix* match, and the prefix renders tools → system →
                # messages. A breakpoint on the system block therefore caches the tools and
                # the system prompt together — the largest thing we re-send every turn, and
                # the one thing that never changes within a run.
                system=[{"type": "text", "text": system, "cache_control": _EPHEMERAL}],
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
            )
            usage = response.usage
            self.usage.record(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
                cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                latency_s=time.perf_counter() - start,
            )
            log.info("%s", self.usage)
            return response

        return self._retry(once, what=f"{self.model} messages.create")

    def _run_tool(self, by_name: dict[str, Tool], call: Any) -> dict[str, Any]:
        """A tool that raises is reported *back to the model*, not up the stack: a bad
        argument is something Claude can fix on the next turn, and usually does."""
        tool = by_name.get(call.name)
        if tool is None:
            return {"content": f"No such tool: {call.name}", "is_error": True}
        try:
            result = tool.run(**(call.input or {}))
        except Exception as exc:  # noqa: BLE001
            log.warning("tool %s raised: %s", call.name, exc)
            return {"content": f"{type(exc).__name__}: {exc}", "is_error": True}
        return {"content": json.dumps(result, default=str)}

    def _validate(self, schema: type[BaseModel], payload: Any) -> BaseModel:
        try:
            return schema.model_validate(payload)
        except ValidationError:
            pass

        # Claude sometimes hands back a *stringified* object where a list or dict was asked
        # for — `{"days": "{\"days\": [...]}"}`, the whole answer JSON-encoded inside its own
        # field. The content is right and the encoding is wrong, so decode it rather than
        # spending a repair turn on a typing mistake. Anything that doesn't decode cleanly
        # falls through to the real error below; nothing is being *guessed* at here.
        try:
            return schema.model_validate(_decode_stringified(payload))
        except (ValidationError, ValueError) as exc:
            raise LLMResponseError(
                f"{self.model} returned a {schema.__name__} that does not validate: {exc}"
            ) from exc


def _move_breakpoint_to(block: dict[str, Any], *, previous: dict[str, Any] | None) -> None:
    """Move the rolling cache breakpoint to the newest tool result.

    It has to *move*, not accumulate: a request may carry at most 4 breakpoints, and a
    16-step tool loop would blow that on turn 5. Dropping the old marker costs nothing —
    caching is a prefix match, so a breakpoint at the end of turn N implicitly covers
    everything turns 1..N-1 wrote. One marker, always at the growth point, is the whole
    mechanism.
    """
    if previous is not None:
        previous.pop("cache_control", None)
    block["cache_control"] = dict(_EPHEMERAL)


def _decode_stringified(payload: Any) -> Any:
    """JSON-decode any field whose value arrived as a string of JSON, unwrapping the case
    where the model nested the whole object inside one of its own keys."""
    if not isinstance(payload, dict):
        return payload

    out: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
            try:
                decoded = json.loads(value)
            except json.JSONDecodeError:
                out[key] = value
                continue
            # `{"days": '{"days": [...]}'}` — the model wrapped the answer in itself.
            if isinstance(decoded, dict) and set(decoded) == {key}:
                decoded = decoded[key]
            out[key] = decoded
        else:
            out[key] = value
    return out
