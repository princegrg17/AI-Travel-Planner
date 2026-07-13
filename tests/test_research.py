"""Phase 6 — TripConstraints → Findings, grounded in the corpus.

The gate this file exists to hold: **100% of Findings resolve to a real Wikivoyage
listing.** Not 95%. Every check downstream — budget, clustering, review — is only worth
what that number is, because a plausible fort that does not exist costs nothing to
generate and everything to act on.

The tests split the way the agent does. The model's judgment (which places, how crowded,
why) is stubbed, so the grounding half — the half that must be exactly right every time and
is not a judgment call at all — is tested offline and exactly. The live tests check the one
thing a model is actually needed for, including the failure it is most prone to: agreeing
that the Taj Mahal is quiet because you told it you hate crowds.
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from planner.agents.research import (
    MAX_SPREAD_KM,
    ResearchFailed,
    coverage_gaps,
    research,
)
from planner.config import WORKER_MODEL
from planner.llm import ClaudeLLM
from planner.models import TripConstraints
from planner.tools.corpus import Corpus


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


class StubLLM:
    """Stands in for the judging half, so the grounding half can be tested exactly."""

    def __init__(self, cities=(), findings=()):
        self.payload = {"cities": list(cities), "findings": list(findings)}
        self.tools = None
        self.user = ""

    def complete(self, *, schema, user, tools=None, **_):
        self.tools, self.user = tools, user
        return schema.model_validate(self.payload)


def pick(name, city="Jaipur", *, priority="nice_to_have", crowd="low", why="forts, as asked"):
    return {
        "city": city,
        "name": name,
        "priority": priority,
        "crowd_level": crowd,
        "why_it_fits": why,
    }


def jaipur_five(**overrides):
    """Three must_do and three nice_to_have, all real listings — one over the per-city
    minimum, so a demotion can be observed without tripping the thin-material check."""
    return [
        pick("Jaigarh Fort", priority="must_do", **overrides),
        pick("Nahargarh Fort", priority="must_do"),
        pick("City Palace", priority="must_do"),
        pick("Jal Mahal"),
        pick("Anokhi Cafe"),
        pick("Hawa Mahal"),
    ]


def constraints(**kw) -> TripConstraints:
    return TripConstraints(
        **{
            "region": "Rajasthan",
            "cities": ["Jaipur"],
            "duration_days": 7,
            "budget_inr": Decimal("60000"),
            "preferences": ["forts", "street food"],
            "avoidances": ["crowds"],
            **kw,
        }
    )


def run(corpus, findings, *, cities=("Jaipur",), **kw):
    llm = StubLLM(cities=cities, findings=findings)
    return research(constraints(**kw), llm=llm, corpus=corpus, allow_web=False), llm


# --- the gate: nothing exists unless the corpus says so ----------------------


def test_every_finding_traces_to_a_real_listing(corpus):
    findings, _ = run(corpus, jaipur_five())

    assert len(findings) == 6
    for f in findings:
        assert corpus.listing(f.city, f.name) is not None
        assert f.source.startswith("https://en.wikivoyage.org/wiki/")


def test_an_invented_fort_is_dropped_not_shipped(corpus):
    """The failure this whole design is built around. 'Amber Palace Fort' sounds real, is
    two words from one that is, and does not exist — so it never becomes a Finding."""
    findings, _ = run(corpus, [*jaipur_five(), pick("Amber Palace Fort", priority="must_do")])

    assert [f.name for f in findings] == [
        "Jaigarh Fort", "Nahargarh Fort", "City Palace", "Jal Mahal", "Anokhi Cafe", "Hawa Mahal",
    ]
    assert not any("Amber Palace" in f.name for f in findings)


def test_a_city_outside_the_trip_is_dropped(corpus):
    findings, _ = run(corpus, [*jaipur_five(), pick("Mehrangarh Fort", city="Jodhpur")])

    assert {f.city for f in findings} == {"Jaipur"}


def test_a_place_in_the_city_slot_is_recovered_not_discarded(corpus):
    """Live, the model once returned `city: "Jaswant Thada"` — it put the place in the city
    field. Dropping that costs a real Jodhpur listing over a clerical error, and one slip can
    take a city below the minimum and fail the whole run. The name still has to resolve to a
    corpus listing, so nothing is being taken on trust."""
    jodhpur = [
        pick("Mehrangarh Fort", city="Mehrangarh Fort", priority="must_do"),  # the slip
        pick("Jaswant Thada", city="Jodhpur", priority="must_do"),
        pick("Umaid Bhawan Palace", city="Jodhpur"),
        pick("Ghanta Ghar", city="Jodhpur"),
        pick("Mandore", city="Jodhpur"),
    ]
    llm = StubLLM(cities=["Jaipur", "Jodhpur"], findings=[*jaipur_five(), *jodhpur])
    findings = research(
        constraints(cities=["Jaipur", "Jodhpur"]), llm=llm, corpus=corpus, allow_web=False
    )

    assert ("Jodhpur", "Mehrangarh Fort") in {(f.city, f.name) for f in findings}


def test_an_ambiguous_recovery_is_refused(corpus):
    """Recovery is only safe while it stays verified. 'Sheesh Mahal' is a real listing in
    *both* Jaipur and Udaipur — guessing which one is how a Udaipur palace lands on a Jaipur
    day, so an ambiguous name is dropped rather than resolved by coin-toss."""
    from planner.agents.research import _city_of

    assert corpus.listing("Jaipur", "Sheesh Mahal") and corpus.listing("Udaipur", "Sheesh Mahal")

    assert _city_of("Sheesh Mahal", ["Jaipur", "Udaipur"], corpus) is None
    assert _city_of("Mehrangarh Fort", ["Jaipur", "Jodhpur"], corpus) == "Jodhpur"
    assert _city_of("Fort of Ozymandias", ["Jaipur", "Jodhpur"], corpus) is None


def test_untyped_listings_never_become_recommendations(corpus):
    """A bare {{listing}} is a consulate or a hospital as often as it is a sight (Phase 1,
    trap 3). Not somewhere to send anyone, whatever the model thinks."""
    other = next(l for l in corpus.find("Delhi", limit=500) if l.kind == "other")
    findings, _ = run(corpus, [*jaipur_five(), pick(other.name, city="Jaipur")])

    assert not any(f.name == other.name for f in findings)


# --- facts come from the listing, never from the model -----------------------


def test_coordinates_and_source_are_read_from_the_corpus(corpus):
    findings, _ = run(corpus, jaipur_five())
    amber = next(f for f in findings if f.name == "Jaigarh Fort")
    listing = corpus.listing("Jaipur", "Jaigarh Fort")

    assert (amber.lat, amber.lon) == (listing.lat, listing.lon)
    assert amber.source == listing.source


def test_a_foreigner_is_costed_at_the_foreigner_rate(corpus):
    """Nahargarh is ₹50 for an Indian and ₹200 for a foreigner. The model is never asked
    for the number, so it cannot get it wrong — and nothing downstream could catch it if
    it did, because the arithmetic stays self-consistent at the wrong rate."""
    resident, _ = run(corpus, jaipur_five(), traveler_type="resident")
    foreign, _ = run(corpus, jaipur_five(), traveler_type="foreigner")

    def cost(findings, name):
        return next(f.est_cost_inr for f in findings if f.name == name)

    assert cost(resident, "Nahargarh Fort") == Decimal("50")
    assert cost(foreign, "Nahargarh Fort") == Decimal("200")


def test_a_priceless_listing_is_costed_at_zero_not_guessed(corpus):
    """The corpus has no price for it. Zero is the absence of a number, not an estimate of
    one — Budget reports it as missing rather than inventing a fare."""
    free = next(l for l in corpus.find("Jaipur", kind="see", limit=200) if l.price_inr is None)
    findings, _ = run(corpus, [*jaipur_five(), pick(free.name)])

    assert next(f.est_cost_inr for f in findings if f.name == free.name) == Decimal("0")


# --- the avoidance is not decoration -----------------------------------------


def test_a_crowded_must_do_is_demoted_for_someone_who_hates_crowds(corpus):
    """The model's enthusiasm does not get to overrule the traveller's one stated
    avoidance. The prompt forbids this pairing; the code enforces it."""
    findings, _ = run(corpus, jaipur_five(crowd="high"))
    jaigarh = next(f for f in findings if f.name == "Jaigarh Fort")

    assert jaigarh.crowd_level == "high"  # the honest label survives
    assert jaigarh.priority == "nice_to_have"  # the contradiction does not
    assert not any(f.crowd_level == "high" and f.priority == "must_do" for f in findings)


def test_a_crowded_must_do_stands_when_crowds_were_never_mentioned(corpus):
    findings, _ = run(corpus, jaipur_five(crowd="high"), avoidances=[])

    assert next(f.priority for f in findings if f.name == "Jaigarh Fort") == "must_do"


# --- thin material is a failure, not a thin plan -----------------------------


def test_too_few_findings_fails_loudly(corpus):
    """An itinerary built on two findings for a city is worse than an honest failure: it
    looks exactly like a real one."""
    with pytest.raises(ResearchFailed, match="must_do"):
        run(corpus, [pick("Jaigarh Fort", priority="must_do"), pick("Jal Mahal")])


def test_a_sight_demoted_for_crowds_still_counts_as_material(corpus):
    """Found live, on the canonical request, and it killed the whole run.

    Jodhpur's headline sight is Mehrangarh Fort, which is genuinely crowded. The demotion
    rule moved it to `nice_to_have` — that took Jodhpur to one `must_do`, under the minimum,
    and Research failed the entire trip for want of material it had actually found.

    The two rules were measuring different things and only one of them knew it. The minimum
    asks whether the corpus *has* enough here to fill a day; the demotion says what the
    traveller wants. Mehrangarh is still on the plan and still gets visited — it is simply not
    sold to them as unmissable."""
    jodhpur = [
        pick("Mehrangarh Fort", city="Jodhpur", priority="must_do", crowd="high"),  # demoted
        pick("Jaswant Thada", city="Jodhpur", priority="must_do"),
        pick("Umaid Bhawan Palace", city="Jodhpur"),
        pick("Ghanta Ghar", city="Jodhpur"),
        pick("Mandore", city="Jodhpur"),
    ]
    llm = StubLLM(cities=["Jodhpur"], findings=jodhpur)

    findings = research(
        constraints(cities=["Jodhpur"]), llm=llm, corpus=corpus, allow_web=False
    )

    mehrangarh = next(f for f in findings if f.name == "Mehrangarh Fort")
    assert mehrangarh.priority == "nice_to_have"  # the avoidance is still honoured
    assert mehrangarh.crowd_level == "high"  # and the honest label survives
    assert len(findings) == 5  # but the city is not declared thin and failed


def test_a_city_of_invented_places_fails_rather_than_thins_out(corpus):
    with pytest.raises(ResearchFailed):
        run(corpus, [pick(f"Fort of Ozymandias {i}", priority="must_do") for i in range(6)])


# --- coverage gaps: the failure no revision can fix --------------------------


def test_a_preference_the_corpus_cannot_serve_is_reported(corpus):
    """The $2.25 lesson. Gemini failed the canonical plan on `matches_stated_interests`
    because street food is genuinely thin in Udaipur's and Jodhpur's `eat` listings — a true
    complaint. The loop then re-ran Research against material that does not exist.

    A coverage limit is a fact about the data, decided in code, before a model is ever asked.
    It becomes a caveat the traveller reads, not a revision they pay for."""
    gaps = coverage_gaps(
        constraints(preferences=["quantum computing museums"]),
        ["Jaipur", "Jodhpur"],
        corpus,
    )

    assert len(gaps) == 1
    assert "quantum computing museums" in gaps[0]
    assert "Jaipur" in gaps[0] and "Jodhpur" in gaps[0]


def test_a_preference_the_corpus_serves_well_is_not_reported(corpus):
    """The check must not fire on a preference the corpus is rich in, or every plan carries
    a caveat and the caveat stops meaning anything."""
    assert coverage_gaps(constraints(preferences=["fort"]), ["Jaipur"], corpus) == []


def test_the_plural_does_not_hide_the_fort(corpus):
    """The first cut of this check reported that **Jodhpur has no forts** — which is close to
    the most wrong a statement about Jodhpur can be. `corpus.find()` ranks on *any* unstemmed
    term, so "forts" never matched "Mehrangarh **Fort**".

    A gap check that invents gaps is worse than none: it would put a false caveat on a plan
    built around exactly the thing it claims is missing."""
    assert coverage_gaps(constraints(preferences=["forts"]), ["Jodhpur"], corpus) == []


def test_the_canonical_request_reports_the_gap_gemini_actually_found(corpus):
    """The tripwire on the whole change. Live, Gemini failed the canonical plan because
    street food is thin in Udaipur and Jodhpur — and it was right. This must now be said in
    code, before the plan is built, instead of discovered by a reviewer and then chased with
    revisions that cannot fix it."""
    canonical = constraints(
        cities=["Jaipur", "Udaipur", "Jodhpur"], preferences=["forts", "street food"]
    )

    gaps = coverage_gaps(canonical, canonical.cities, corpus)

    assert len(gaps) == 1  # forts are well covered; street food is not
    assert "street food" in gaps[0]
    assert "Udaipur" in gaps[0] and "Jodhpur" in gaps[0]
    assert "Jaipur" not in gaps[0]  # Jaipur really does have the kachori and the lassi


# --- region-only: Research chooses the cities --------------------------------


def test_a_region_only_request_offers_candidates_with_coverage(corpus):
    """'5 days in Kerala' names no city. The shortlist is computed in Python from coverage,
    because coverage is the one thing the model cannot see and the one thing that decides
    whether a day there is real."""
    llm = StubLLM(
        cities=["Kochi"],
        findings=[
            pick("Chinese Fishing Nets", city="Kochi", priority="must_do", why="backwaters"),
            pick("Dutch Palace", city="Kochi", priority="must_do", why="backwaters"),
            pick("David Hall", city="Kochi", why="backwaters"),
            pick("Princess Street", city="Kochi", why="backwaters"),
            pick("VOC Gate", city="Kochi", why="backwaters"),
        ],
    )
    c = TripConstraints(
        region="Kerala", cities=[], duration_days=5,
        budget_inr=Decimal("40000"), preferences=["backwaters"], avoidances=["temples"],
    )
    findings = research(c, llm=llm, corpus=corpus, allow_web=False)

    assert {f.city for f in findings} == {"Kochi"}
    assert "Candidate cities" in llm.user
    assert "Kochi" in llm.user and "listings" not in llm.user.split("## The trip")[0]
    # Coverage is on the table, in the brief, not left to be recalled.
    assert "see" in llm.user


def test_a_city_that_was_not_on_offer_is_refused(corpus):
    """The shortlist is the whole point — a model that plans a day in a city the corpus
    barely covers has written fiction, however famous the city is."""
    llm = StubLLM(cities=["Mumbai"], findings=jaipur_five())
    c = TripConstraints(region="Kerala", cities=[], duration_days=5)

    with pytest.raises(ResearchFailed, match="chose no city"):
        research(c, llm=llm, corpus=corpus, allow_web=False)


def test_cities_sprawled_across_a_region_are_refused(corpus):
    """Jaisalmer and Mount Abu are a long way apart. A plan that strings them together is a
    transit itinerary, not a holiday."""
    llm = StubLLM(cities=["Delhi", "Chennai"], findings=[])
    c = TripConstraints(region="India", cities=[], duration_days=5)

    with pytest.raises(ResearchFailed, match=f"transit itinerary|{MAX_SPREAD_KM}|km apart"):
        research(c, llm=llm, corpus=corpus, allow_web=False)


def test_named_cities_are_never_trimmed_by_the_model(corpus):
    """The traveller said Jaipur and Jodhpur. That is not a suggestion."""
    llm = StubLLM(
        cities=["Jaipur"],  # the model tried to drop one
        findings=[
            *jaipur_five(),
            pick("Mehrangarh Fort", city="Jodhpur", priority="must_do"),
            pick("Jaswant Thada", city="Jodhpur", priority="must_do"),
            pick("Umaid Bhawan Palace", city="Jodhpur"),
            pick("Ghanta Ghar", city="Jodhpur"),
            pick("Mandore", city="Jodhpur"),
        ],
    )
    findings = research(
        constraints(cities=["Jaipur", "Jodhpur"]), llm=llm, corpus=corpus, allow_web=False
    )

    assert {f.city for f in findings} == {"Jaipur", "Jodhpur"}


# --- the tool surface --------------------------------------------------------


def test_web_search_is_offered_but_capped_and_optional(corpus):
    from planner.tools.web import MAX_SEARCHES_PER_RUN

    llm = StubLLM(cities=["Jaipur"], findings=jaipur_five())
    research(constraints(), llm=llm, corpus=corpus, allow_web=True)

    names = [getattr(t, "name", "") for t in llm.tools]
    assert names == ["find_listings", "city_coverage", "web_search"]
    assert llm.tools[-1].spec["max_uses"] == MAX_SEARCHES_PER_RUN


def test_find_listings_never_returns_untyped_listings(corpus):
    """The tool is the only source of recommendations, so the consulates are filtered at
    the tool, not left for the model to sidestep."""
    llm = StubLLM(cities=["Jaipur"], findings=jaipur_five())
    research(constraints(), llm=llm, corpus=corpus, allow_web=False)
    find = next(t for t in llm.tools if t.name == "find_listings")

    assert all(r["kind"] != "other" for r in find.run(city="Delhi", limit=20))


def test_find_listings_prices_at_the_travelers_own_rate(corpus):
    """What the model sees when choosing is what the itinerary will be costed at. If those
    two disagree, the model is choosing against a price nobody pays."""
    llm = StubLLM(cities=["Jaipur"], findings=jaipur_five())
    research(constraints(traveler_type="foreigner"), llm=llm, corpus=corpus, allow_web=False)
    find = next(t for t in llm.tools if t.name == "find_listings")

    amber = next(r for r in find.run(city="Jaipur", query="Amber Fort") if r["name"] == "Amber Fort")
    assert amber["cost_inr"] == 500.0  # ₹100 is the resident rate


# --- live: the half a model is actually needed for ---------------------------

live = pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")


@pytest.fixture(scope="module")
def claude() -> ClaudeLLM:
    return ClaudeLLM(WORKER_MODEL)


@live
@pytest.mark.live
def test_live_the_canonical_request_grounds_completely(corpus, claude):
    findings = research(constraints(cities=["Jaipur", "Udaipur", "Jodhpur"]), llm=claude, corpus=corpus)

    for f in findings:
        assert corpus.listing(f.city, f.name) is not None, f"{f.name} is not in the corpus"
    for city in ("Jaipur", "Udaipur", "Jodhpur"):
        here = [f for f in findings if f.city == city]
        assert sum(f.priority == "must_do" for f in here) >= 2
        assert sum(f.priority == "nice_to_have" for f in here) >= 3


@live
@pytest.mark.live
def test_live_the_optimism_trap(corpus, claude):
    """If a headline monument comes back `low` because the traveller said they hate crowds,
    the prompt is being agreeable rather than useful — and the avoidance is now decoration.
    The Taj Mahal is not quiet. It has never been quiet."""
    c = TripConstraints(
        region="Uttar Pradesh", cities=["Agra"], duration_days=2,
        budget_inr=Decimal("20000"), preferences=["Mughal history"], avoidances=["crowds"],
    )
    findings = research(c, llm=claude, corpus=corpus)
    taj = [f for f in findings if "Taj Mahal" in f.name]

    assert not any(f.crowd_level == "low" for f in taj), "the Taj Mahal is not quiet"
    assert not any(f.crowd_level == "high" and f.priority == "must_do" for f in findings)


@live
@pytest.mark.live
def test_live_kerala_yields_a_defensible_city_set(corpus, claude):
    """Region-only: the planner must choose, and choose cities that exist, have coverage,
    and are within sane reach of each other."""
    c = TripConstraints(
        region="Kerala", cities=[], duration_days=5,
        budget_inr=Decimal("40000"), preferences=["backwaters"], avoidances=["temples"],
    )
    findings = research(c, llm=claude, corpus=corpus)
    cities = {f.city for f in findings}

    assert 1 <= len(cities) <= 4
    assert cities <= set(corpus.cities_in("Kerala"))
    for f in findings:
        assert corpus.listing(f.city, f.name) is not None
