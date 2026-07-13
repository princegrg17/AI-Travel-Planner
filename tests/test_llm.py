"""Phase 3 — the adapters.

Two layers, on purpose:

- **Stubbed clients** (most of this file). The tool loop, the retry, the garbage-in
  path — these are our logic, not the provider's, and they must be testable offline,
  deterministically, on every commit. A test that needs $0.002 and a network is a test
  that gets skipped.
- **Live calls**, marked `live` and skipped without keys. The stub can only prove the
  code does what I think the API does; only a real call proves the API agrees.

  pytest -m live
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, Field

from planner.config import REVIEW_MODEL, WORKER_MODEL
from planner.llm import ClaudeLLM, GeminiLLM, LLMError, LLMResponseError, Tool, Usage
from planner.llm.claude import ANSWER_TOOL
from planner.llm.quota import Quota


class Answer(BaseModel):
    """A trivial shared schema — the point is that both providers can fill it in."""

    city: str
    population: int = Field(ge=0)


# --- stub plumbing ----------------------------------------------------------

USAGE = SimpleNamespace(
    input_tokens=100,
    output_tokens=20,
    cache_creation_input_tokens=0,
    cache_read_input_tokens=0,
)


def _tool_use(name: str, payload: dict, id_: str = "t1"):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=payload)


class FakeAnthropic:
    """Replays a scripted list of responses, recording what it was sent."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return SimpleNamespace(content=nxt, usage=USAGE)


class FakeGemini:
    def __init__(self, *texts):
        self._texts = list(texts)
        self.requests: list[dict] = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, **kwargs):
        self.requests.append(kwargs)
        nxt = self._texts.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return SimpleNamespace(text=nxt, usage_metadata=SimpleNamespace(
            prompt_token_count=100, candidates_token_count=20
        ))


def claude(*responses) -> ClaudeLLM:
    return ClaudeLLM(WORKER_MODEL, client=FakeAnthropic(*responses))


def gemini(*texts) -> GeminiLLM:
    # A quota of its own, with no state file. Gemini allows 20 requests/day and the
    # planner needs every one of them — an offline test that spends the real budget on a
    # fake client would silently starve the actual reviewer.
    return GeminiLLM(
        REVIEW_MODEL,
        client=FakeGemini(*texts),
        quota=Quota(rpm=1000, tpm=10**9, rpd=10**6, state_path=None),
    )


# --- both adapters, same schema ---------------------------------------------


def test_both_adapters_return_a_validated_instance_of_the_same_schema():
    """The whole point of the protocol: agent code sees Pydantic, not an SDK."""
    from_claude = claude([_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 3000000})]).complete(
        system="s", user="u", schema=Answer
    )
    from_gemini = gemini('{"city": "Jaipur", "population": 3000000}').complete(
        system="s", user="u", schema=Answer
    )

    assert from_claude == from_gemini == Answer(city="Jaipur", population=3_000_000)


def test_usage_is_recorded_so_the_revision_loop_has_a_baseline():
    llm = claude([_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 1})])
    llm.complete(system="s", user="u", schema=Answer)

    assert llm.usage.calls == 1
    assert llm.usage.input_tokens == 100
    assert llm.usage.cost_usd > 0  # priced, not just counted
    assert WORKER_MODEL in str(llm.usage)


# --- Claude: the tool loop --------------------------------------------------


def test_claude_completes_a_two_step_tool_loop():
    lookups: list[str] = []

    def population_of(city: str) -> int:
        lookups.append(city)
        return 3_100_000

    tool = Tool(
        name="population_of",
        description="Population of an Indian city.",
        input_schema={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
        run=population_of,
    )

    llm = claude(
        [_tool_use("population_of", {"city": "Jaipur"})],  # step 1: reach for the tool
        [_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 3_100_000})],  # step 2: answer
    )
    answer = llm.complete(system="s", user="u", schema=Answer, tools=[tool])

    assert answer.population == 3_100_000
    assert lookups == ["Jaipur"]  # the tool actually ran
    assert llm.usage.calls == 2 and llm.usage.tool_calls == 1

    # The tool result was fed back as a tool_result block keyed to the call id.
    # messages[2] — the client records the live list, so index rather than take [-1].
    result_block = llm._client.requests[1]["messages"][2]["content"][0]
    assert result_block["tool_use_id"] == "t1"
    assert "3100000" in result_block["content"]


# --- prompt caching: the fix for the loop that pays for itself a dozen times -----


def _a_tool() -> Tool:
    return Tool(
        name="population_of",
        description="Population of an Indian city.",
        input_schema={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
        run=lambda city: 3_100_000,
    )


def test_the_stable_prefix_is_cached():
    """Caching is a prefix match, and the prefix renders tools → system → messages. A
    breakpoint on the system block therefore caches the system prompt *and* the tool
    schemas — the largest thing re-sent on every one of 16 turns, and the one thing that
    never changes within a run."""
    llm = claude([_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 1})])
    llm.complete(system="a large system prompt", user="u", schema=Answer, tools=[_a_tool()])

    system = llm._client.requests[0]["system"]
    assert system[0]["text"] == "a large system prompt"
    assert system[0]["cache_control"] == {"type": "ephemeral"}


def test_the_breakpoint_moves_to_the_newest_tool_result():
    """The rolling breakpoint is the mechanism. Turn N reads everything turns 1..N-1 wrote,
    so the fat `find_listings` payload from turn 2 is paid for once, not a dozen times."""
    llm = claude(
        [_tool_use("population_of", {"city": "Jaipur"}, id_="t1")],
        [_tool_use("population_of", {"city": "Jodhpur"}, id_="t2")],
        [_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 1})],
    )
    llm.complete(system="s", user="u", schema=Answer, tools=[_a_tool()])

    # The final request is the one that matters: it carries the whole history.
    sent = llm._client.requests[-1]["messages"]
    marked = [b for m in sent for b in m["content"] if isinstance(b, dict) and "cache_control" in b]

    assert len(marked) == 1, "the breakpoint must move, not accumulate — 4 is the hard cap"
    assert marked[0]["tool_use_id"] == "t2"  # the newest result, i.e. the growth point


def test_cached_tokens_are_priced_at_their_real_rate():
    """A run reporting 300k input tokens and one reporting 300k *cached* tokens differ by
    ~10x in cost and by nothing else. If the accounting can't see the difference, neither
    can we — and the whole point of this change is to be able to prove it worked."""
    usage = Usage(model=WORKER_MODEL)
    usage.record(input_tokens=0, output_tokens=0, latency_s=0, cache_read_tokens=1_000_000)

    full_price = Usage(model=WORKER_MODEL)
    full_price.record(input_tokens=1_000_000, output_tokens=0, latency_s=0)

    assert usage.cost_usd == pytest.approx(full_price.cost_usd * 0.1)
    assert usage.cache_hit_rate == 1.0


def test_a_raising_tool_is_reported_to_the_model_not_up_the_stack():
    """A bad argument is something Claude can fix next turn. Don't crash the run."""

    def explode(city: str) -> int:
        raise KeyError(f"no such city: {city}")

    tool = Tool(name="explode", description="", input_schema={"type": "object"}, run=explode)
    llm = claude(
        [_tool_use("explode", {"city": "Atlantis"})],
        [_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 1})],
    )
    answer = llm.complete(system="s", user="u", schema=Answer, tools=[tool])

    assert answer.city == "Jaipur"
    error_block = llm._client.requests[1]["messages"][2]["content"][0]
    assert error_block["is_error"] is True
    assert "Atlantis" in error_block["content"]


def test_claude_gives_up_loudly_rather_than_looping_forever():
    from planner.llm.base import MAX_TOOL_STEPS

    prose = [SimpleNamespace(type="text", text="Sure! Here's a plan…")]
    llm = claude(*[prose] * MAX_TOOL_STEPS)

    with pytest.raises(LLMError, match=ANSWER_TOOL):
        llm.complete(system="s", user="u", schema=Answer)


# --- garbage in, exception out (never a half-populated object) --------------


def test_a_stringified_answer_is_decoded_not_rejected():
    """Claude sometimes JSON-encodes the answer inside its own field. The content is right
    and only the encoding is wrong, so decode it rather than burn a repair turn on a typing
    mistake — nothing here is guessed, it either parses as the schema or it doesn't."""
    import json

    payload = {"city": "Jaipur", "population": json.dumps({"population": 3_000_000})}
    llm = claude([_tool_use(ANSWER_TOOL, payload)])

    assert llm.complete(system="s", user="u", schema=Answer).population == 3_000_000


def test_claude_repairs_an_invalid_answer_once():
    """Live, this is one item in a list of nine coming back without its `name`. Raising
    immediately throws away the eight good ones over a sampling slip — and a schema
    violation, unlike a bad idea, is something the model can fix if you tell it what broke."""
    broken = [_tool_use(ANSWER_TOOL, {"city": "Jaipur"})]  # population missing
    fixed = [_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 3_000_000})]
    llm = claude(broken, fixed)

    answer = llm.complete(system="s", user="u", schema=Answer)

    assert answer.population == 3_000_000
    # The model was told what it broke, not just asked again.
    sent = llm._client.requests[-1]["messages"]
    repair = next(
        block
        for m in sent
        if isinstance(m.get("content"), list)
        for block in m["content"]
        if isinstance(block, dict) and block.get("is_error")
    )
    assert "does not validate" in repair["content"] and ANSWER_TOOL in repair["content"]


def test_claude_garbage_raises_after_the_one_repair():
    """Two strikes and it is a real failure, not a flake. A half-populated object must never
    reach an agent — it would look like a bug in whichever one touched it next."""
    broken = [_tool_use(ANSWER_TOOL, {"city": "Jaipur"})]  # population missing
    llm = claude(broken, broken)

    with pytest.raises(LLMResponseError, match="does not validate"):
        llm.complete(system="s", user="u", schema=Answer)


def test_gemini_garbage_raises():
    with pytest.raises(LLMResponseError, match="does not validate"):
        gemini("I'm sorry, I can't help with that.").complete(
            system="s", user="u", schema=Answer
        )


def test_gemini_empty_response_raises_rather_than_reading_as_a_pass():
    """A blocked or truncated response is a *failure*. For Review, silently treating it
    as anything else is exactly the fail-open bug the architecture forbids."""
    with pytest.raises(LLMResponseError, match="no text"):
        gemini("").complete(system="s", user="u", schema=Answer)


# --- retry ------------------------------------------------------------------


def test_one_retry_on_a_transient_error_then_success(monkeypatch):
    import anthropic

    monkeypatch.setattr("time.sleep", lambda _: None)
    import httpx

    transient = anthropic.InternalServerError(
        "boom",
        response=httpx.Response(500, request=httpx.Request("POST", "https://api.anthropic.com")),
        body=None,
    )
    llm = claude(transient, [_tool_use(ANSWER_TOOL, {"city": "Jaipur", "population": 1})])

    assert llm.complete(system="s", user="u", schema=Answer).city == "Jaipur"


def test_a_non_transient_error_is_not_retried():
    """A 400 fails identically the second time; retrying it just doubles the latency
    of a bug."""
    llm = claude(ValueError("malformed request"), ValueError("malformed request"))
    with pytest.raises(LLMError, match="malformed request"):
        llm.complete(system="s", user="u", schema=Answer)
    assert len(llm._client.requests) == 1


# --- the honest seam --------------------------------------------------------


def test_gemini_refuses_tools_rather_than_ignoring_them():
    """Not a unified abstraction. Gemini here has no tool loop, and says so."""
    tool = Tool(name="t", description="", input_schema={"type": "object"}, run=lambda: None)
    with pytest.raises(LLMError, match="does not do tool use"):
        gemini("{}").complete(system="s", user="u", schema=Answer, tools=[tool])


# --- live -------------------------------------------------------------------

live = pytest.mark.skipif(
    not (os.environ.get("ANTHROPIC_API_KEY") and os.environ.get("GOOGLE_API_KEY")),
    reason="needs both API keys",
)


@live
@pytest.mark.live
def test_live_both_providers_fill_the_same_schema():
    prompt = "The capital of Rajasthan, India, and its approximate population."
    a = ClaudeLLM(WORKER_MODEL).complete(system="Answer factually.", user=prompt, schema=Answer)
    g = GeminiLLM(REVIEW_MODEL).complete(system="Answer factually.", user=prompt, schema=Answer)

    assert a.city.lower() == g.city.lower() == "jaipur"
    assert a.population > 1_000_000 and g.population > 1_000_000
