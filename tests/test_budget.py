"""Phase 8 — what the trip costs, at this traveller's own rate.

Almost all of this is offline and exact, because almost none of it is judgment: every rupee
in a `BudgetPlan` is arithmetic over real corpus listings, and arithmetic has a right answer.
The model is consulted for one thing only — *which* computed saving to make — and that is
the only thing stubbed here.

The test this whole phase exists for is `test_a_foreigner_pays_the_foreigner_rate`. An
itinerary costed at the resident rate is self-consistent at every step: every number adds
up, nothing downstream catches it, and no human reading the plan ever notices. Only the
corpus catches it, which is why Phase 1 crawled one.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from planner.agents.budget import BudgetFailed, cost, envelope, recost
from planner.config import WORKER_MODEL
from planner.llm import ClaudeLLM
from planner.models import Block, BudgetPlan, DayPlan, Finding, Itinerary, Transit, TripConstraints
from planner.tools.corpus import Corpus

AMBER_FORT_RESIDENT = Decimal("100")
AMBER_FORT_FOREIGNER = Decimal("500")


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


def constraints(**kw) -> TripConstraints:
    return TripConstraints(
        **{
            "region": "Rajasthan",
            "cities": ["Jaipur", "Jodhpur"],
            "duration_days": 4,
            "budget_inr": Decimal("60000"),
            "preferences": ["forts", "street food"],
            "avoidances": ["crowds"],
            **kw,
        }
    )


def finding(name, city, corpus, *, kind="sight", priority="must_do", traveler="resident"):
    """Grounded from the real listing, exactly as Research would have built it."""
    listing = corpus.listing(city, name)
    assert listing is not None, f"{name} is not in the corpus — fix the fixture, not the test"
    return Finding(
        city=city,
        name=listing.name,
        kind=kind,
        priority=priority,
        crowd_level="low",
        est_cost_inr=Decimal(str(round(listing.cost_for(traveler) or 0))),
        lat=listing.lat,
        lon=listing.lon,
        why_it_fits="forts, as asked",
        source=listing.source,
    )


def day(n, city, *findings, transit=None, lodging="Old City") -> DayPlan:
    times = ("morning", "afternoon", "evening")
    return DayPlan(
        day=n,
        city=city,
        lodging_area=lodging,
        blocks=[
            Block(time_of_day=t, finding=f, travel_minutes=20)
            for t, f in zip(times, findings)
        ],
        intercity_transit=transit,
    )


class StubLLM:
    """Stands in for the one judgment Budget makes: which of the computed savings to take."""

    def __init__(self, chosen: list[int]):
        self.chosen = chosen
        self.user = ""

    def complete(self, *, schema, user, **_):
        self.user = user
        return schema.model_validate(
            {"chosen": [{"id": i, "rationale": "cheaper, same trip"} for i in self.chosen]}
        )


# --- the envelope: caps before there is a plan --------------------------------


def test_envelope_fits_the_budget(corpus):
    plan = envelope(constraints(), corpus=corpus)

    assert plan.total <= Decimal("60000")
    assert plan.total == plan.stay + plan.transport + plan.food + plan.activities


def test_envelope_scales_down_rather_than_exceeding_a_tight_budget(corpus):
    """₹8,000 does not buy 4 days in Rajasthan at median rates. The caps say so by shrinking
    — a cap above the budget is not a cap."""
    plan = envelope(constraints(budget_inr=Decimal("8000")), corpus=corpus)

    assert plan.total <= Decimal("8000")
    assert plan.stay > 0 and plan.food > 0  # scaled, not zeroed


def test_envelope_sizes_a_region_only_request(corpus):
    """Research is choosing Kerala's cities right now, in parallel. The envelope has to be
    sized for that trip without knowing which cities it picked."""
    plan = envelope(
        TripConstraints(region="Kerala", duration_days=5, budget_inr=Decimal("40000")),
        corpus=corpus,
    )

    assert 0 < plan.total <= Decimal("40000")


def test_envelope_refuses_a_trip_of_unstated_length(corpus):
    with pytest.raises(BudgetFailed, match="unstated length"):
        envelope(constraints(duration_days=None), corpus=corpus)


# --- costing a real draft ------------------------------------------------------


def test_a_foreigner_pays_the_foreigner_rate(corpus):
    """**The test that justifies Phase 1.** Amber Fort is ₹100 for an Indian and ₹500 for a
    foreigner, and an itinerary costed at the wrong one is wrong in a way nothing else can
    see: every number in it still adds up."""
    where = constraints(traveler_type="foreigner", cities=["Jaipur"], duration_days=1)
    days = [day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus, traveler="foreigner"))]

    plan = cost(where, days, corpus=corpus)

    assert plan.activities == AMBER_FORT_FOREIGNER
    assert plan.activities != AMBER_FORT_RESIDENT


def test_a_resident_pays_the_resident_rate(corpus):
    where = constraints(cities=["Jaipur"], duration_days=1)
    days = [day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus))]

    assert cost(where, days, corpus=corpus).activities == AMBER_FORT_RESIDENT


def test_the_corpus_overrules_a_finding_that_carries_the_wrong_price(corpus):
    """Research reads the price from the same listing, so the two should agree. If they ever
    don't, the corpus is right — costing from `est_cost_inr` would make Budget an amplifier
    for an upstream mistake instead of a check on it."""
    where = constraints(traveler_type="foreigner", cities=["Jaipur"], duration_days=1)
    lying = finding("Amber Fort", "Jaipur", corpus).model_copy(
        update={"est_cost_inr": AMBER_FORT_RESIDENT}  # the resident rate, for a foreigner
    )

    assert cost(where, [day(1, "Jaipur", lying)], corpus=corpus).activities == AMBER_FORT_FOREIGNER


def test_the_total_is_the_sum_of_its_parts(corpus):
    where = constraints()
    days = [
        day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus)),
        day(2, "Jaipur", finding("Hawa Mahal", "Jaipur", corpus)),
    ]

    plan = cost(where, days, corpus=corpus)
    assert plan.total == plan.stay + plan.transport + plan.food + plan.activities
    assert plan.stay > 0  # one night, in Jaipur, at a real median


def test_an_overnight_train_is_a_hotel_night_nobody_pays_for(corpus):
    """The whole reason to prefer it: it saves a bed as well as a day."""
    where = constraints()
    hop = Transit(
        origin="Jaipur",
        dest="Jodhpur",
        mode="overnight_train",
        duration_minutes=390,
        cost_inr=Decimal("500"),
        overnight=True,
    )
    sight = finding("Amber Fort", "Jaipur", corpus)
    slept_on_a_train = [day(1, "Jaipur", sight), day(2, "Jodhpur", sight, transit=hop)]
    slept_in_a_hotel = [day(1, "Jaipur", sight), day(2, "Jaipur", sight)]

    on_train = cost(where, slept_on_a_train, corpus=corpus)
    in_hotel = cost(where, slept_in_a_hotel, corpus=corpus)

    assert on_train.stay == 0  # night 1 was on the train; night 2 is the last night
    assert in_hotel.stay > 0


def test_a_missing_price_is_reported_not_guessed(corpus):
    """An invented number silently corrupts every total above it, and it is invisible: it
    looks exactly like a real one."""
    where = constraints(cities=["Jaipur"], duration_days=1)
    invented = finding("Amber Fort", "Jaipur", corpus).model_copy(
        update={"name": "Amber Palace Fort"}  # plausible; not in the corpus
    )

    plan = cost(where, [day(1, "Jaipur", invented)], corpus=corpus)

    assert plan.activities == 0
    assert any("Amber Palace Fort" in m for m in plan.missing_prices)


def test_transport_counts_the_hop_and_the_autos(corpus):
    where = constraints()
    hop = Transit(
        origin="Jaipur",
        dest="Jodhpur",
        mode="train",
        duration_minutes=300,
        cost_inr=Decimal("640"),
    )
    days = [
        day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus)),
        day(2, "Jodhpur", finding("Mehrangarh Fort", "Jodhpur", corpus), transit=hop),
    ]

    assert cost(where, days, corpus=corpus).transport > Decimal("640")  # the train, plus autos


def test_costing_refuses_an_empty_draft(corpus):
    with pytest.raises(BudgetFailed, match="no days"):
        cost(constraints(), [], corpus=corpus)


def test_a_foreigner_is_told_the_flight_is_not_included(corpus):
    """Otherwise they read "₹60,000, all in" and assume it flew them here."""
    where = constraints(traveler_type="foreigner", cities=["Jaipur"], duration_days=1)
    plan = cost(where, [day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus))], corpus=corpus)

    assert any("airfare" in x for x in plan.excludes)


# --- swaps: proposals that have to actually close the gap ----------------------


def over_budget_draft(corpus, budget="12000") -> tuple[TripConstraints, list[DayPlan]]:
    """Real Jaipur prices, against a budget too small for them. ₹12,000 over 5 days is over
    at median rates but reachable at the cheaper end — which is the case swaps are *for*."""
    where = constraints(cities=["Jaipur"], duration_days=5, budget_inr=Decimal(budget))
    sight = finding("Amber Fort", "Jaipur", corpus)
    spare = finding("Hawa Mahal", "Jaipur", corpus, priority="nice_to_have")
    return where, [day(n, "Jaipur", sight, spare) for n in range(1, 6)]


def test_an_over_budget_draft_says_so_and_closes_the_gap(corpus):
    where, days = over_budget_draft(corpus)

    plan = cost(where, days, corpus=corpus)
    overage = plan.total - where.budget_inr

    assert plan.over_budget
    assert plan.swaps
    assert sum((s.saves_inr for s in plan.swaps), Decimal(0)) >= overage


def test_the_model_chooses_the_swaps_but_the_code_finishes_them(corpus):
    """A swap set that doesn't close the gap is a gesture, not a proposal. If the model picks
    one small saving, the code adds the rest — in savings order — until the gap is closed."""
    where, days = over_budget_draft(corpus)
    llm = StubLLM(chosen=[])  # the model proposes nothing at all

    plan = cost(where, days, corpus=corpus, llm=llm)
    overage = plan.total - where.budget_inr

    assert sum((s.saves_inr for s in plan.swaps), Decimal(0)) >= overage
    assert "Candidate savings" in llm.user
    assert "street food" in llm.user  # it is told what they came for


def test_the_model_may_not_invent_a_swap(corpus):
    """Ids out of range are dropped, not costed. A saving that isn't in the candidate list
    doesn't exist in the corpus either."""
    where, days = over_budget_draft(corpus)

    plan = cost(where, days, corpus=corpus, llm=StubLLM(chosen=[999]))

    assert all(s.saves_inr > 0 for s in plan.swaps)
    assert plan.swaps  # code closed the gap after the invention was dropped


def test_a_must_do_is_never_proposed_as_a_saving(corpus):
    """Dropping a must_do is dropping the reason they came."""
    where, days = over_budget_draft(corpus)

    plan = cost(where, days, corpus=corpus)

    assert not any("Amber Fort" in s.drop for s in plan.swaps)  # must_do
    assert plan.swaps


def test_a_trip_that_does_not_fit_says_so_rather_than_inventing_a_saving(corpus):
    """₹6,000 does not buy 5 days in Jaipur — not even at the cheapest bed and the cheapest
    plate the corpus knows of. The swaps say how far they get, `over_budget` stays true, and
    the revision loop is told the trip does not fit. A fictional saving here would be a
    ₹6,000 plan that costs ₹15,000 on arrival."""
    where, days = over_budget_draft(corpus, budget="6000")

    plan = cost(where, days, corpus=corpus)

    assert plan.over_budget
    assert plan.swaps  # everything the corpus can offer...
    assert sum((s.saves_inr for s in plan.swaps), Decimal(0)) < plan.total - where.budget_inr
    assert all(s.saves_inr > 0 for s in plan.swaps)  # ...and not one rupee more


def test_a_plan_within_budget_proposes_nothing(corpus):
    where = constraints(cities=["Jaipur"], duration_days=1, budget_inr=Decimal("60000"))

    plan = cost(where, [day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus))], corpus=corpus)

    assert not plan.over_budget
    assert plan.swaps == []


def test_recost_leaves_the_itinerary_untouched(corpus):
    """Budget is not a writer. The Orchestrator is the only one (architecture.md §4)."""
    where = constraints(cities=["Jaipur"], duration_days=1)
    itinerary = Itinerary(
        constraints=where,
        days=[day(1, "Jaipur", finding("Amber Fort", "Jaipur", corpus))],
        budget=BudgetPlan(stay=0, transport=0, food=0, activities=0, total=0),
        summary="a draft",
    )
    before = itinerary.model_dump_json()

    recost(itinerary, corpus=corpus)

    assert itinerary.model_dump_json() == before


# --- live: the one judgment a model is actually needed for ---------------------

live = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.fixture(scope="module")
def claude() -> ClaudeLLM:
    return ClaudeLLM(model=WORKER_MODEL)


@live
@pytest.mark.live
def test_live_the_swaps_close_the_gap_and_spare_what_they_came_for(corpus, claude):
    where, days = over_budget_draft(corpus)

    plan = cost(where, days, corpus=corpus, llm=claude)
    overage = plan.total - where.budget_inr

    assert plan.over_budget
    assert sum((s.saves_inr for s in plan.swaps), Decimal(0)) >= overage
    assert not any("Amber Fort" in s.drop for s in plan.swaps)
    assert all(s.rationale.strip() for s in plan.swaps)
