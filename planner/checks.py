"""The mechanical half of Review. Pure Python, no LLM, no network.

Everything here is a fact about the plan that can be *decided*, not judged — day
counts, arithmetic, whether a place exists, what a ticket costs. An LLM adds nothing
to any of it and can only add a way to be wrong: a model that "checks" arithmetic is a
model that can be talked out of the answer. So these run in code, always, and they run
even when Gemini is unreachable (architecture.md §4, fail-closed).

Two of them are the reason Phase 1 crawled a real corpus at all:

- `findings_exist_in_corpus` — every recommendation must round-trip to a real
  Wikivoyage listing. No LLM can talk past this one.
- `attractions_priced_for_traveler` — a foreigner pays ₹500 at Amber Fort, not ₹100.
  An itinerary costed at the wrong rate is *internally consistent at every step*, so
  no reviewer, human or model, catches it by reading. Only the corpus catches it.

What is deliberately NOT here: whether the plan matches "forts and street food",
whether it really avoids crowds, whether the pacing is sane. Those are judgment, they
go to Gemini, and mixing them in here would let a mechanical pass masquerade as a
real review.
"""

from __future__ import annotations

from decimal import Decimal

from planner.models import (
    MAX_INTRACITY_TRANSIT_MIN,
    Check,
    Itinerary,
)
from planner.tools.corpus import Corpus

#: Ticket prices drift and agents round. ₹20 of slack on a ₹100-vs-₹500 gap still
#: catches the thing this is for, without failing a plan over a rounding cent.
PRICE_TOLERANCE_INR = Decimal("20")

#: Kinds that have an admission price in the corpus. Food and lodging are costed by
#: the Budget agent from medians, not per-listing, so they're out of scope here.
PRICED_KINDS = {"sight", "experience"}


def run_mechanical(itinerary: Itinerary, corpus: Corpus) -> list[Check]:
    """Every check that can be decided in code. Order is severity, roughly."""
    return [
        _day_count(itinerary),
        _cities_covered(itinerary),
        _budget_within_limit(itinerary),
        _intracity_transit_cap(itinerary),
        _intercity_hop_count(itinerary),
        _findings_exist_in_corpus(itinerary, corpus),
        _attractions_priced_for_traveler(itinerary, corpus),
    ]


def _day_count(it: Itinerary) -> Check:
    want = it.constraints.duration_days
    got = len(it.days)
    if want is None:
        # The user never said how long. That is a question for them, not a licence to
        # plan any length and call it correct — so the check reports rather than passes.
        return Check(
            name="day_count",
            passed=False,
            evidence=f"the request states no trip length; this plan assumes {got} day(s)",
        )
    return Check(
        name="day_count",
        passed=got == want,
        evidence=f"itinerary has {got} day(s); the request asked for {want}",
    )


def _cities_covered(it: Itinerary) -> Check:
    planned = {d.city.casefold() for d in it.days}
    missing = [c for c in it.constraints.cities if c.casefold() not in planned]
    return Check(
        name="cities_covered",
        passed=not missing,
        evidence=(
            f"all requested cities appear: {sorted(planned)}"
            if not missing
            else f"requested but never visited: {missing}"
        ),
    )


def _budget_within_limit(it: Itinerary) -> Check:
    total, cap = it.budget.total, it.constraints.budget_inr
    if cap is None:
        return Check(
            name="budget_within_limit",
            passed=False,
            evidence=f"the request states no budget; this plan costs ₹{total:,.0f}, unchecked",
        )
    over = total - cap
    return Check(
        name="budget_within_limit",
        passed=total <= cap,
        evidence=(
            f"₹{total:,.0f} of a ₹{cap:,.0f} budget"
            if total <= cap
            else f"₹{total:,.0f} exceeds the ₹{cap:,.0f} budget by ₹{over:,.0f}"
        ),
    )


def _intracity_transit_cap(it: Itinerary) -> Check:
    """Intra-city only: an intercity hop has its own day (see _intercity_hop_count).

    The cap exists because Indian traffic is not European — 8 km in Delhi can be 45
    minutes. A day spent mostly in a car is not a day of the trip.
    """
    bad = [(d.day, d.transit_minutes) for d in it.days if d.transit_minutes > MAX_INTRACITY_TRANSIT_MIN]
    return Check(
        name="intracity_transit_cap",
        passed=not bad,
        evidence=(
            f"no day exceeds {MAX_INTRACITY_TRANSIT_MIN} min of local transit"
            if not bad
            else "over the "
            + f"{MAX_INTRACITY_TRANSIT_MIN} min cap: "
            + ", ".join(f"day {d} at {m} min" for d, m in bad)
        ),
    )


def _intercity_hop_count(it: Itinerary) -> Check:
    """n cities need at most n-1 hops. More means the plan is backtracking, and every
    extra hop is a half-day burned in transit."""
    hops = [d.intercity_transit for d in it.days if d.intercity_transit]
    cities = {d.city.casefold() for d in it.days}
    allowed = max(len(cities) - 1, 0)
    return Check(
        name="intercity_hop_count",
        passed=len(hops) <= allowed,
        evidence=(
            f"{len(hops)} hop(s) across {len(cities)} cities (≤{allowed} allowed)"
            if len(hops) <= allowed
            else f"{len(hops)} hops for {len(cities)} cities — the route backtracks: "
            + " → ".join(f"{h.origin}→{h.dest}" for h in hops)
        ),
    )


def _findings_exist_in_corpus(it: Itinerary, corpus: Corpus) -> Check:
    """100%, not 95%. The gate that makes every other claim in the plan trustworthy."""
    invented = [
        f"{f.name} ({f.city})" for f in it.findings if corpus.listing(f.city, f.name) is None
    ]
    total = len(it.findings)
    return Check(
        name="findings_exist_in_corpus",
        passed=not invented,
        evidence=(
            f"all {total} recommendation(s) trace to a Wikivoyage listing"
            if not invented
            else f"{len(invented)} of {total} do not exist in the corpus: {invented}"
        ),
    )


def _attractions_priced_for_traveler(it: Itinerary, corpus: Corpus) -> Check:
    """The India-specific trap. A foreigner costed at resident rates understates the
    activities budget ~5x, and every number in the plan still adds up."""
    traveler = it.constraints.traveler_type
    wrong: list[str] = []
    checked = 0

    for f in it.findings:
        if f.kind not in PRICED_KINDS:
            continue
        listing = corpus.listing(f.city, f.name)
        if listing is None:
            continue  # already reported by findings_exist_in_corpus
        expected = listing.cost_for(traveler)
        if expected is None:
            continue  # the corpus has no price; the Budget agent must say so, not guess
        checked += 1
        if abs(f.est_cost_inr - Decimal(str(expected))) > PRICE_TOLERANCE_INR:
            resident = listing.cost_for("resident")
            wrong.append(
                f"{f.name}: costed at ₹{f.est_cost_inr:,.0f}, but a {traveler} pays "
                f"₹{expected:,.0f}"
                + (f" (₹{resident:,.0f} is the resident rate)" if traveler == "foreigner" else "")
            )

    return Check(
        name="attractions_priced_for_traveler",
        passed=not wrong,
        evidence=(
            f"all {checked} priced attraction(s) costed at the {traveler} rate"
            if not wrong
            else f"costed at the wrong rate for a {traveler}: " + "; ".join(wrong)
        ),
    )
