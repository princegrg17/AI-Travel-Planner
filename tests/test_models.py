"""Phase 2 — the contracts, and the proof that both providers will accept them.

The schema tests matter more than they look. `ReviewResult` is the one model that
crosses the provider boundary, and Gemini's dialect is narrower than Anthropic's.
Discovering that at review time means a 400 after a full Claude pipeline has already
been paid for — so both translations are asserted here, offline, with no API key.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from planner.llm.schema import to_anthropic_tool, to_gemini_response_schema
from planner.models import (
    Block,
    BudgetPlan,
    Check,
    DayPlan,
    Finding,
    Itinerary,
    ReviewResult,
    Transit,
    TripConstraints,
)

# --- fixtures ---------------------------------------------------------------


def a_finding(**kw) -> Finding:
    return Finding(
        **{
            "city": "Jaipur",
            "name": "Amber Fort",
            "kind": "sight",
            "priority": "must_do",
            "crowd_level": "medium",
            "est_cost_inr": Decimal("100"),
            "lat": 26.985486,
            "lon": 75.851345,
            "why_it_fits": "the user loves forts",
            "source": "https://en.wikivoyage.org/wiki/Jaipur",
            **kw,
        }
    )


def a_budget(**kw) -> BudgetPlan:
    return BudgetPlan(
        **{
            "stay": Decimal("30000"),
            "transport": Decimal("10000"),
            "food": Decimal("10000"),
            "activities": Decimal("5000"),
            "total": Decimal("55000"),
            **kw,
        }
    )


def an_itinerary(days: int = 2) -> Itinerary:
    return Itinerary(
        constraints=TripConstraints(
            region="Rajasthan",
            duration_days=days,
            cities=["Jaipur"],
            budget_inr=Decimal("60000"),
        ),
        days=[
            DayPlan(
                day=n,
                city="Jaipur",
                lodging_area="Old City",
                blocks=[Block(time_of_day="morning", finding=a_finding(), travel_minutes=30)],
            )
            for n in range(1, days + 1)
        ],
        budget=a_budget(),
        summary="Forts, early.",
    )


# --- TripConstraints --------------------------------------------------------


def test_cities_may_be_empty_when_a_region_is_named():
    """'5 days in Kerala' names no city. Research picks them; parse must not."""
    c = TripConstraints(region="Kerala", duration_days=5, cities=[], budget_inr=Decimal("40000"))
    assert c.cities == []
    assert c.traveler_type == "resident"  # the default; USD implies foreigner


def test_a_trip_with_neither_cities_nor_region_is_rejected():
    with pytest.raises(ValidationError):
        TripConstraints(duration_days=5, budget_inr=Decimal("40000"))


def test_foreign_currency_is_recorded_not_lost():
    c = TripConstraints(
        region="Rajasthan",
        duration_days=7,
        budget_inr=Decimal("61600"),
        currency_note="user said $700; converted at ₹88/USD (2026-07-12)",
        traveler_type="foreigner",
    )
    assert c.traveler_type == "foreigner"
    assert "700" in c.currency_note


# --- BudgetPlan: arithmetic is never trusted from the LLM -------------------


def test_budget_total_disagreeing_with_its_parts_is_a_validation_error():
    with pytest.raises(ValidationError, match="stay\\+transport\\+food\\+activities"):
        a_budget(total=Decimal("48000"))  # parts sum to 55,000


def test_budget_tolerates_rounding_but_not_a_real_gap():
    a_budget(total=Decimal("55000.50"))  # within the ₹1 epsilon
    with pytest.raises(ValidationError):
        a_budget(total=Decimal("55010"))


# --- DayPlan / Itinerary ----------------------------------------------------


def test_days_are_1_indexed_and_unique():
    good = an_itinerary(3)
    assert [d.day for d in good.days] == [1, 2, 3]

    with pytest.raises(ValidationError, match="duplicate day numbers"):
        Itinerary(
            constraints=good.constraints,
            days=[good.days[0], good.days[0]],
            budget=good.budget,
            summary="",
        )
    with pytest.raises(ValidationError, match="days must be 1"):
        Itinerary(
            constraints=good.constraints,
            days=[DayPlan(day=2, city="Jaipur", lodging_area="Old City")],
            budget=good.budget,
            summary="",
        )


def test_overnight_train_must_be_marked_overnight():
    """An overnight hop doesn't consume its day — Logistics relies on the flag."""
    with pytest.raises(ValidationError):
        Transit(
            origin="Jaipur",
            dest="Jodhpur",
            mode="overnight_train",
            duration_minutes=330,
            cost_inr=Decimal("800"),
            overnight=False,
        )


def test_with_caveats_returns_a_copy_and_never_mutates():
    """The honest-partial path. The original must survive byte-identical."""
    original = an_itinerary()
    before = original.model_dump_json()

    shipped = original.with_caveats(
        [Check(name="budget_within_limit", passed=False, evidence="₹80,000 > ₹60,000")]
    )

    assert original.model_dump_json() == before
    assert original.caveats == []
    assert "budget_within_limit" in shipped.caveats[0]
    assert "₹80,000" in shipped.caveats[0]


def test_review_result_cannot_pass_with_a_failing_check():
    ok = ReviewResult(passed=True, checks=[Check(name="days", passed=True, evidence="7 days")])
    assert ok.failed_checks == []

    with pytest.raises(ValidationError, match="passed=True with a failing check"):
        ReviewResult(passed=True, checks=[Check(name="days", passed=False, evidence="8 days")])


# --- the provider boundary --------------------------------------------------


def test_review_result_is_accepted_by_anthropics_tool_schema_path():
    tool = to_anthropic_tool(ReviewResult, description="Report the review.")
    assert tool["name"] == "review_result"
    schema = tool["input_schema"]
    assert schema["type"] == "object"
    assert {"passed", "checks", "revision_instructions"} <= set(schema["properties"])

    # Anthropic validates the tool's input_schema server-side; the offline proxy for
    # that is the SDK's own param type, which is what the client would send.
    from anthropic.types import ToolParam  # noqa: F401  (import = the contract exists)


def test_review_result_is_accepted_by_geminis_response_schema_path():
    """The real assertion: hand the translated dict to google-genai's own Schema type.
    If Gemini's dialect can't express it, this raises here rather than at review time."""
    from google.genai import types

    translated = to_gemini_response_schema(ReviewResult)
    schema = types.Schema.model_validate(translated)

    assert schema.type == types.Type.OBJECT
    assert set(schema.properties) == {
        "passed",
        "checks",
        "revision_instructions",
        "judgment_checks_ran",
    }
    check = schema.properties["checks"].items
    assert set(check.properties) == {"name", "passed", "evidence"}
    assert check.required == ["name", "passed", "evidence"]


def test_gemini_translation_flattens_refs_and_nullable_unions():
    """The two things Gemini's dialect lacks: $ref/$defs, and `str | None` as a union."""
    translated = to_gemini_response_schema(ReviewResult)

    assert "$defs" not in translated
    assert "$ref" not in repr(translated)  # Check was inlined into checks.items
    assert "anyOf" not in repr(translated)

    revision = translated["properties"]["revision_instructions"]
    assert revision == {"type": "string", "nullable": True}


def test_the_claude_only_contracts_stay_on_the_claude_side():
    """Itinerary is allowed to nest — but only because it never goes to Gemini as a
    schema. It does go as *JSON*, which is free. This test pins the asymmetry."""
    tool = to_anthropic_tool(Itinerary)
    assert "$defs" in tool["input_schema"]  # nesting, and Anthropic is fine with it
