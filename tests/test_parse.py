"""Phase 5 — free text → TripConstraints.

The stakes here are unlike anywhere else in the pipeline: **a mis-parse is invisible to
every agent downstream.** Research, Logistics and Budget see only `TripConstraints`; if
the parse invents a ₹50,000 budget, nothing below it can tell that apart from a budget the
user typed. They will plan against it, cost it, and ship it, all perfectly correctly.

So the tests split the way the code does. The deterministic half — currency, aliases,
routes, corpus validation, the foreigner inference — is stubbed and offline, because none
of it is a judgment call and all of it must be exactly right every time. The live tests
check only the thing a model is genuinely needed for: reading the sentence.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from planner.agents.orchestrator import UnknownDestination, parse
from planner.config import ORCHESTRATOR_MODEL
from planner.llm import ClaudeLLM
from planner.tools.corpus import Corpus
from planner.tools.fx import UnknownCurrency, to_inr

CANONICAL = (
    "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. "
    "Love forts and street food, hate crowds."
)


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


class StubLLM:
    """Stands in for the reading half, so the deciding half can be tested exactly."""

    def __init__(self, **extraction):
        self.extraction = extraction

    def complete(self, *, schema, **_):
        return schema.model_validate(self.extraction)


def parsed(corpus, **extraction):
    return parse("<raw request>", llm=StubLLM(**extraction), corpus=corpus)


# --- currency: converted once, in code, at a pinned rate ---------------------


def test_dollars_convert_and_imply_a_foreign_traveller(corpus):
    """$700 ≈ ₹61,600 — but the *consequential* half is `traveler_type`. A foreigner pays
    ₹500 at Amber Fort, not ₹100. Get this wrong and the activities budget is 5x light,
    with every downstream number still internally consistent."""
    c = parsed(corpus, budget_amount="700", budget_currency="$", cities=["Jaipur"])

    assert c.budget_inr == Decimal("61600")
    assert c.traveler_type == "foreigner"
    assert "$700" in c.currency_note and "88" in c.currency_note
    # An inference, not a fact — so it is disclosed, not buried.
    assert any("assumed foreign" in u for u in c.unstated)


def test_rupees_are_not_converted_and_imply_nothing(corpus):
    c = parsed(corpus, budget_amount="60000", budget_currency="₹", cities=["Jaipur"])

    assert c.budget_inr == Decimal("60000")
    assert c.traveler_type == "resident"
    assert c.currency_note is None  # nothing was converted, so there is nothing to disclose
    assert not any("assumed foreign" in u for u in c.unstated)


def test_an_unknown_currency_stops_rather_than_inventing_a_rate():
    with pytest.raises(UnknownCurrency, match="No pinned rate"):
        to_inr(Decimal("500"), "SGD")


# --- aliases and routes: a dict, not a prompt --------------------------------


@pytest.mark.parametrize(
    "typed,expected",
    [("Bombay", "Mumbai"), ("Bengaluru", "Bangalore"), ("Benares", "Varanasi"),
     ("Calcutta", "Kolkata"), ("Madras", "Chennai"), ("jaipur", "Jaipur")],
)
def test_city_aliases_resolve_to_corpus_titles(corpus, typed, expected):
    """Every one of these returns None from `corpus.resolve()` on its own — an
    unresolved city is a hard parse failure, so the alias layer is load-bearing."""
    assert parsed(corpus, cities=[typed]).cities == [expected]


def test_golden_triangle_expands_to_its_three_cities(corpus):
    """A named route, not a region. Expanding it in code keeps Research from having to
    recall it from training data — i.e. from guessing."""
    c = parsed(corpus, region="Golden Triangle", budget_amount="2000", budget_currency="$")

    assert c.cities == ["Delhi", "Agra", "Jaipur"]
    assert c.region is None
    assert c.traveler_type == "foreigner"  # USD, end to end


def test_duplicate_cities_collapse(corpus):
    assert parsed(corpus, cities=["Jaipur", "jaipur", "JAIPUR"]).cities == ["Jaipur"]


# --- region-only is a complete parse, not a gap ------------------------------


def test_a_region_with_no_cities_parses_and_does_not_fail(corpus):
    """'5 days in Kerala' names no city, and that is *correct*. Choosing cities needs
    coverage data the parser doesn't have — it is Research's job (Phase 6)."""
    c = parsed(corpus, duration_days=5, budget_amount="40000", budget_currency="₹",
               region="Kerala", preferences=["backwaters"], avoidances=["temples"])

    assert c.cities == []
    assert c.region == "Kerala"
    assert c.avoidances == ["temples"]  # a negative preference is an avoidance
    assert corpus.cities_in("Kerala")  # and Research will have something to choose from


def test_regional_shorthand_resolves(corpus):
    assert parsed(corpus, region="the Northeast").region == "North-Eastern India"


# --- nothing is invented -----------------------------------------------------


def test_a_bare_request_invents_no_budget_and_no_duration(corpus):
    """'Plan a trip to India'. The tempting failure is a helpful default — 7 days,
    ₹50,000 — which is indistinguishable downstream from something the user said."""
    c = parsed(corpus, region="India", unstated=["travel dates", "interests"])

    assert c.duration_days is None
    assert c.budget_inr is None
    assert set(c.missing) == {"duration_days", "budget_inr"}
    assert any("length" in u for u in c.unstated) and any("budget" in u for u in c.unstated)
    assert any("which region" in u for u in c.unstated)


def test_missing_fields_are_recorded_even_if_the_model_forgets_to_say_so(corpus):
    """A safety net under the prompt: an absent budget is absent whether or not the model
    remembered to mention it."""
    c = parsed(corpus, cities=["Jaipur"], unstated=[])

    assert set(c.missing) == {"duration_days", "budget_inr"}
    assert "trip length" in c.unstated and "budget" in c.unstated


# --- an unknown destination fails loudly -------------------------------------


def test_a_destination_outside_the_corpus_fails_loudly(corpus):
    """A hallucinated town is the worst output this system could produce: a confident,
    complete, entirely fictional itinerary. Stop instead, and say what we do have."""
    with pytest.raises(UnknownDestination, match="Wakanda"):
        parsed(corpus, cities=["Wakanda"], duration_days=5)

    with pytest.raises(UnknownDestination) as exc:
        parsed(corpus, region="Tuscany", duration_days=5)
    assert "India only" in str(exc.value)


def test_a_trip_with_no_destination_at_all_is_rejected(corpus):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        parsed(corpus, duration_days=5, budget_amount="40000", budget_currency="₹")


# --- live: the half a model is actually needed for ---------------------------

live = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.fixture(scope="module")
def claude() -> ClaudeLLM:
    return ClaudeLLM(ORCHESTRATOR_MODEL)


@live
@pytest.mark.live
def test_live_canonical_request_parses_exactly(corpus, claude):
    c = parse(CANONICAL, llm=claude, corpus=corpus)

    assert c.duration_days == 7
    assert sorted(c.cities) == ["Jaipur", "Jodhpur", "Udaipur"]
    assert c.region == "Rajasthan"
    assert c.budget_inr == Decimal("60000")
    assert c.traveler_type == "resident"
    assert {"forts", "street food"} <= {p.casefold() for p in c.preferences}
    assert any("crowd" in a.casefold() for a in c.avoidances)
    assert c.unstated  # dates, party size, pace — none of which were said


@live
@pytest.mark.live
def test_live_a_bare_request_invents_nothing(corpus, claude):
    c = parse("Plan a trip to India", llm=claude, corpus=corpus)

    assert c.duration_days is None, "invented a duration"
    assert c.budget_inr is None, "invented a budget"
    assert len(c.unstated) >= 3


@live
@pytest.mark.live
def test_live_a_usd_budget_converts_and_implies_foreigner_rates(corpus, claude):
    c = parse("Golden Triangle, 7 days, $2,000, history and street food", llm=claude, corpus=corpus)

    assert c.cities == ["Delhi", "Agra", "Jaipur"]
    assert c.budget_inr == Decimal("176000")  # 2000 x 88, in code
    assert c.traveler_type == "foreigner"
    assert "$2,000" in c.currency_note


@live
@pytest.mark.live
def test_live_region_only_request_names_no_cities(corpus, claude):
    c = parse("5 days in Kerala on ₹40,000, backwaters and no temples", llm=claude, corpus=corpus)

    assert c.region == "Kerala"
    assert c.cities == [], "the parser chose cities; that is Research's job, with coverage data"
    assert c.duration_days == 5 and c.budget_inr == Decimal("40000")
    assert any("temple" in a.casefold() for a in c.avoidances), "a negative preference must land in avoidances"
