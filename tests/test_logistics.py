"""Phase 7 — Findings → DayPlans, with real coordinates.

What makes this phase testable at all is that the geography is arithmetic. "Every same-day
pair of findings is within a computed radius" is a hard assertion — but only because the
clustering was computed in Python from the corpus's coordinates in the first place. Had we
asked a model to eyeball what was near what, this file would be grading its own homework.

So: the model's judgment (which cluster gets which day, what to see at dawn, where to
sleep) is stubbed, and everything the code decides — clusters, traffic minutes, the transit
cap, whether a train eats its day — is tested exactly, offline.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from planner.agents.logistics import LogisticsFailed, plan_days
from planner.config import WORKER_MODEL
from planner.llm import ClaudeLLM
from planner.models import MAX_INTRACITY_TRANSIT_MIN, Finding, TripConstraints
from planner.tools import geo
from planner.tools.corpus import Corpus


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


def finding(name, city="Jaipur", *, corpus=None, priority="must_do", crowd="low"):
    """Built from the real listing, exactly as Research would have grounded it."""
    listing = corpus.listing(city, name)
    assert listing is not None, f"{name} is not in the corpus — fix the fixture, not the test"
    return Finding(
        city=city,
        name=listing.name,
        kind="sight",
        priority=priority,
        crowd_level=crowd,
        est_cost_inr=Decimal(str(round(listing.price_inr or 0))),
        lat=listing.lat,
        lon=listing.lon,
        why_it_fits="forts, as asked",
        source=listing.source,
    )


class StubLLM:
    """Stands in for the sequencing judgment, so the arithmetic can be tested exactly."""

    def __init__(self, days):
        self.days = days
        self.user = ""

    def complete(self, *, schema, user, **_):
        self.user = user
        return schema.model_validate({"days": self.days})


def day(n, city, *blocks, lodging="Old City"):
    times = ("morning", "afternoon", "evening")
    return {
        "day": n,
        "city": city,
        "lodging_area": lodging,
        "blocks": [{"time_of_day": t, "finding": b} for t, b in zip(times, blocks)],
    }


def constraints(**kw) -> TripConstraints:
    return TripConstraints(
        **{
            "region": "Rajasthan",
            "cities": ["Jaipur"],
            "duration_days": 2,
            "budget_inr": Decimal("60000"),
            "preferences": ["forts"],
            "avoidances": ["crowds"],
            **kw,
        }
    )


# --- clustering is arithmetic ------------------------------------------------


def test_the_hill_forts_cluster_together(corpus):
    """Amber, Jaigarh and Nahargarh sit on one ridge, within a few km of each other. They
    land on one day because that is a fact in the coordinates — not because a model had a
    feeling about Rajasthani geography."""
    forts = [finding(n, corpus=corpus) for n in ("Amber Fort", "Jaigarh Fort", "Nahargarh Fort")]
    city_palace = finding("City Palace", corpus=corpus)

    groups = geo.cluster([*forts, city_palace])
    hills = next(g for g in groups if any(f.name == "Amber Fort" for f in g))

    # All three, by chaining: Amber→Nahargarh is 8.5 routed km and Jaigarh sits between
    # them. That is what single-linkage buys — a string of sights along one ridge is one
    # day's circuit, however long the string. (City Palace chains in too: Nahargarh
    # overlooks the old city from 2.4 km away. The cluster proposes what *could* share a
    # day; the 90-minute cap decides what actually does.)
    assert {f.name for f in hills} >= {"Amber Fort", "Jaigarh Fort", "Nahargarh Fort"}
    assert geo.spread_km(forts) <= geo.MAX_SAME_DAY_SPREAD_KM  # still one day's geography


def test_indian_traffic_is_not_european():
    """8 km in Delhi is not 16 minutes. If travel time is naive haversine ÷ 30 km/h, every
    plan comes out optimistic and the 90-minute cap quietly stops binding."""
    assert geo.travel_minutes("Delhi", 8) >= 30
    assert geo.travel_minutes("Delhi", 8) > geo.travel_minutes("Jaipur", 8)
    assert geo.travel_minutes("Jaipur", 0.1) == geo.MIN_HOP_MINUTES  # nothing is instant


def test_an_ungeocoded_place_is_not_assumed_to_be_next_door(corpus):
    """Half the corpus has no coordinates. Costing those legs at zero is how the cap stops
    biting — so they cost a typical cross-town hop instead."""
    a = finding("Amber Fort", corpus=corpus).model_copy(update={"lat": None, "lon": None})
    b = finding("City Palace", corpus=corpus)

    assert geo.distance_between(a, b) == geo.UNGEOCODED_HOP_KM


# --- travel minutes are computed, never accepted -----------------------------


def test_travel_minutes_come_from_the_coordinates_not_the_model(corpus):
    findings = [finding(n, corpus=corpus) for n in ("Amber Fort", "Jaigarh Fort")]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort", "Jaigarh Fort"), day(2, "Jaipur", "City Palace")])
    findings.append(finding("City Palace", corpus=corpus))

    days = plan_days(constraints(), findings, llm=llm, corpus=corpus)
    hotel_leg, fort_to_fort = [b.travel_minutes for b in days[0].blocks]

    assert hotel_leg == geo.travel_minutes("Jaipur", geo.LODGING_HOP_KM)
    assert fort_to_fort == geo.travel_minutes(
        "Jaipur", geo.distance_between(days[0].blocks[0].finding, days[0].blocks[1].finding)
    )


def test_blocks_are_reordered_into_the_day(corpus):
    """A day listed out of order would be costed as a day spent zigzagging, because the legs
    are computed from the sequence."""
    findings = [finding(n, corpus=corpus) for n in ("Amber Fort", "Jaigarh Fort")]
    llm = StubLLM(
        [
            {
                "day": 1,
                "city": "Jaipur",
                "lodging_area": "Old City",
                "blocks": [
                    {"time_of_day": "afternoon", "finding": "Jaigarh Fort"},
                    {"time_of_day": "morning", "finding": "Amber Fort"},
                ],
            }
        ]
    )

    days = plan_days(constraints(duration_days=1), findings, llm=llm, corpus=corpus)

    assert [b.finding.name for b in days[0].blocks] == ["Amber Fort", "Jaigarh Fort"]


# --- the cap and the same-day radius are enforced, not requested -------------


def test_a_day_spread_across_the_city_is_refused(corpus):
    """The hard assertion of Phase 7. These two are real, both in Delhi, and far apart — a
    day holding both is two days' worth of geography, and no travel-minutes number the model
    could write would make it otherwise."""
    far = [
        finding("Qutub Minar", city="Delhi", corpus=corpus),
        finding("Red Fort", city="Delhi", corpus=corpus),
    ]
    assert geo.spread_km(far) > geo.MAX_SAME_DAY_SPREAD_KM  # the fixture is honest

    llm = StubLLM([day(1, "Delhi", "Qutub Minar", "Red Fort")])
    c = constraints(cities=["Delhi"], region=None, duration_days=1)

    with pytest.raises(LogisticsFailed, match="km|cap"):
        plan_days(c, far, llm=llm, corpus=corpus)


def test_the_transit_cap_binds(corpus):
    findings = [
        finding("Qutub Minar", city="Delhi", corpus=corpus),
        finding("Red Fort", city="Delhi", corpus=corpus),
    ]
    minutes = sum(geo.leg_minutes("Delhi", findings))

    assert minutes > MAX_INTRACITY_TRANSIT_MIN, "Delhi traffic should blow the cap on this pair"


def test_a_day_may_not_exceed_three_blocks(corpus):
    """Caught at the schema, so a fourth block comes back to the model as a validation error
    it can fix — not as a dead run three agents deep. The post-hoc check in `_validate` still
    backs it up for anything that reaches DayPlan by another route."""
    from pydantic import ValidationError

    names = ("Amber Fort", "Jaigarh Fort", "Nahargarh Fort", "Hawa Mahal")
    findings = [finding(n, corpus=corpus) for n in names]
    llm = StubLLM(
        [
            {
                "day": 1,
                "city": "Jaipur",
                "lodging_area": "Old City",
                "blocks": [
                    {"time_of_day": t, "finding": n}
                    for t, n in zip(("morning", "afternoon", "evening", "evening"), names)
                ],
            }
        ]
    )

    with pytest.raises(ValidationError, match="at most 3"):
        plan_days(constraints(duration_days=1), findings, llm=llm, corpus=corpus)


# --- the day count and the route ---------------------------------------------


def test_the_wrong_number_of_days_is_refused(corpus):
    findings = [finding("Amber Fort", corpus=corpus)]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort")])

    with pytest.raises(LogisticsFailed, match="7-day"):
        plan_days(constraints(duration_days=7), findings, llm=llm, corpus=corpus)


def test_a_city_with_findings_but_no_days_is_refused(corpus):
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Mehrangarh Fort", city="Jodhpur", corpus=corpus),
    ]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort"), day(2, "Jaipur", "Amber Fort")])

    with pytest.raises(LogisticsFailed, match="no days"):
        plan_days(constraints(cities=["Jaipur", "Jodhpur"]), findings, llm=llm, corpus=corpus)


def test_a_backtracking_route_is_refused(corpus):
    """Jaipur → Jodhpur → Jaipur burns most of two days on trains to see nothing new."""
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Mehrangarh Fort", city="Jodhpur", corpus=corpus),
    ]
    llm = StubLLM(
        [
            day(1, "Jaipur", "Amber Fort"),
            day(2, "Jodhpur", "Mehrangarh Fort"),
            day(3, "Jaipur", "Amber Fort"),
        ]
    )
    c = constraints(cities=["Jaipur", "Jodhpur"], duration_days=3)

    with pytest.raises(LogisticsFailed, match="backtrack"):
        plan_days(c, findings, llm=llm, corpus=corpus)


def test_a_place_that_was_never_a_finding_cannot_be_scheduled(corpus):
    """Logistics sequences what Research grounded. The corpus gate is not reopened here."""
    findings = [finding("Amber Fort", corpus=corpus)]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort", "Hawa Mahal")])

    with pytest.raises(LogisticsFailed, match="Hawa Mahal"):
        plan_days(constraints(duration_days=1), findings, llm=llm, corpus=corpus)


# --- intercity: the train is built in code -----------------------------------


def test_the_hop_is_built_from_the_corpus_not_the_model(corpus):
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Mehrangarh Fort", city="Jodhpur", corpus=corpus),
    ]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort"), day(2, "Jodhpur", "Mehrangarh Fort")])

    days = plan_days(constraints(cities=["Jaipur", "Jodhpur"]), findings, llm=llm, corpus=corpus)
    hop = days[1].intercity_transit

    assert days[0].intercity_transit is None  # you don't travel to where you already are
    assert (hop.origin, hop.dest) == ("Jaipur", "Jodhpur")
    assert hop.mode == "overnight_train" and hop.overnight
    assert hop.cost_inr == Decimal(str(corpus.intercity("Jaipur", "Jodhpur")["est_cost_inr"]))


def test_an_overnight_train_does_not_eat_its_day(corpus):
    """The reason to prefer it: the travelling happens while they sleep, so the day is still
    a full day. A 7-hour *daytime* train would not get this exemption."""
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Mehrangarh Fort", city="Jodhpur", corpus=corpus),
        finding("Jaswant Thada", city="Jodhpur", corpus=corpus),
    ]
    llm = StubLLM(
        [
            day(1, "Jaipur", "Amber Fort"),
            day(2, "Jodhpur", "Mehrangarh Fort", "Jaswant Thada"),
        ]
    )

    days = plan_days(constraints(cities=["Jaipur", "Jodhpur"]), findings, llm=llm, corpus=corpus)

    assert days[1].intercity_transit.overnight
    assert len(days[1].blocks) == 2  # a full day survives the hop


def test_a_long_daytime_hop_eats_its_day(corpus):
    """A 5h+ train and three sights is a plan that lies about the clock."""
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Gateway of India", city="Mumbai", corpus=corpus),
        finding("Chhatrapati Shivaji Maharaj Vastu Sangrahalaya", city="Mumbai", corpus=corpus),
    ]
    llm = StubLLM(
        [
            day(1, "Jaipur", "Amber Fort"),
            day(
                2,
                "Mumbai",
                "Gateway of India",
                "Chhatrapati Shivaji Maharaj Vastu Sangrahalaya",
            ),
        ]
    )
    c = constraints(cities=["Jaipur", "Mumbai"], region=None)
    hop = corpus.intercity("Jaipur", "Mumbai")
    assert not hop["overnight"], "the fixture assumes this is a flight, not a sleeper"

    with pytest.raises(LogisticsFailed, match="mostly a train|blocks"):
        plan_days(c, findings, llm=llm, corpus=corpus)


def test_the_one_block_a_day_eating_hop_allows_cannot_be_in_the_morning(corpus):
    """Found live, by Gemini, on the canonical request — and it had shipped.

    A 5.8h Udaipur→Jodhpur train, and Ghanta Ghar scheduled for 09:00 the same day. The block
    cap was satisfied (one block), every number was self-consistent, and the plan was simply
    impossible: you cannot be on a morning train and at a sight the same morning.

    Capping how *much* a travel day holds says nothing about *when* it holds it."""
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Gateway of India", city="Mumbai", corpus=corpus),
    ]
    morning_after_a_six_hour_train = {
        "day": 2,
        "city": "Mumbai",
        "lodging_area": "Colaba",
        "blocks": [{"time_of_day": "morning", "finding": "Gateway of India"}],
    }
    llm = StubLLM([day(1, "Jaipur", "Amber Fort"), morning_after_a_six_hour_train])
    c = constraints(cities=["Jaipur", "Mumbai"], region=None)

    with pytest.raises(LogisticsFailed, match="on the train then"):
        plan_days(c, findings, llm=llm, corpus=corpus)


def test_a_day_eating_hop_may_still_hold_an_evening(corpus):
    """The rule is about the clock, not a punishment: they arrive, they eat, that is the day."""
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Gateway of India", city="Mumbai", corpus=corpus),
    ]
    evening_arrival = {
        "day": 2,
        "city": "Mumbai",
        "lodging_area": "Colaba",
        "blocks": [{"time_of_day": "evening", "finding": "Gateway of India"}],
    }
    llm = StubLLM([day(1, "Jaipur", "Amber Fort"), evening_arrival])

    days = plan_days(
        constraints(cities=["Jaipur", "Mumbai"], region=None), findings, llm=llm, corpus=corpus
    )

    assert [b.time_of_day for b in days[1].blocks] == ["evening"]


# --- the brief hands over arithmetic, not vibes ------------------------------


def test_the_brief_gives_the_model_computed_clusters_and_hops(corpus):
    findings = [
        finding("Amber Fort", corpus=corpus),
        finding("Jaigarh Fort", corpus=corpus),
        finding("Mehrangarh Fort", city="Jodhpur", corpus=corpus),
    ]
    llm = StubLLM([day(1, "Jaipur", "Amber Fort"), day(2, "Jodhpur", "Mehrangarh Fort")])
    plan_days(constraints(cities=["Jaipur", "Jodhpur"]), findings, llm=llm, corpus=corpus)

    assert "Cluster 1" in llm.user and "km across" in llm.user
    assert "km/h here" in llm.user  # the city's real traffic speed
    assert "overnight" in llm.user.lower()  # the Jaipur→Jodhpur sleeper, offered up front


# --- live --------------------------------------------------------------------

live = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.fixture(scope="module")
def claude() -> ClaudeLLM:
    return ClaudeLLM(WORKER_MODEL)


@live
@pytest.mark.live
def test_live_the_canonical_request_sequences(corpus, claude):
    """7 days across Jaipur, Jodhpur and Udaipur, with named train legs — and every day
    verifiably inside one cluster."""
    from planner.agents.research import research

    c = TripConstraints(
        region="Rajasthan",
        cities=["Jaipur", "Jodhpur", "Udaipur"],
        duration_days=7,
        budget_inr=Decimal("60000"),
        preferences=["forts", "street food"],
        avoidances=["crowds"],
    )
    findings = research(c, llm=claude, corpus=corpus, allow_web=False)
    days = plan_days(c, findings, llm=claude, corpus=corpus)

    assert len(days) == 7
    assert {d.city for d in days} == {"Jaipur", "Jodhpur", "Udaipur"}

    hops = [d.intercity_transit for d in days if d.intercity_transit]
    assert len(hops) == 2  # three cities, two hops, no backtracking
    assert all(h.mode in ("train", "overnight_train", "flight", "bus", "taxi") for h in hops)

    for d in days:
        assert d.transit_minutes <= MAX_INTRACITY_TRANSIT_MIN
        assert geo.spread_km([b.finding for b in d.blocks]) <= geo.MAX_SAME_DAY_SPREAD_KM
