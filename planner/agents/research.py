"""Destination Research: `TripConstraints` → `list[Finding]`, grounded in the corpus.

The division of labour is the same one that runs through the Orchestrator, and it is what
makes the anti-hallucination gate cheap to hold:

- **Claude judges.** Which places are worth this traveller's time, how crowded they really
  are, why each one answers something they asked for, and — when they named a region rather
  than cities — which cities to go to at all.
- **Python states the facts.** Coordinates, source URL, and the ticket price *at this
  traveller's own rate* are read out of the corpus listing here, in code. The model is never
  asked for them, so it can never get them wrong.

That is why `_Pick` is so much thinner than `Finding`: the model returns a **reference** to
a listing (city + name) plus its judgment, and `_ground()` turns it into a Finding using the
listing itself. A Finding therefore cannot exist unless its listing does — the 100% corpus
gate (implementation plan, Phase 6) holds by construction rather than by luck, and
`checks.findings_exist_in_corpus` becomes a second lock on a door that is already shut.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field

from planner.llm.base import LLM, ServerTool, Tool
from planner.models import CrowdLevel, Finding, Priority, TripConstraints
from planner.tools.corpus import Corpus, Listing
from planner.tools.web import web_search

log = logging.getLogger("planner.agents.research")

PROMPT = (Path(__file__).resolve().parents[2] / "prompts" / "research.md").read_text(
    encoding="utf-8"
)

#: Phase 6's exit criteria, per city. Below this the itinerary has nothing to choose from
#: and the Logistics agent starts padding days with whatever is left.
MIN_MUST_DO = 2
MIN_NICE_TO_HAVE = 3

#: How many cities to offer the model for a region-only request. Enough to choose from,
#: few enough that it must actually choose.
CANDIDATE_CITIES = 12

#: A region-only trip that sprawls further than this is a transit itinerary, not a holiday:
#: Kerala's Kochi→Thiruvananthapuram is ~250 km, Rajasthan's Jaipur→Jaisalmer ~740 km. Only
#: applied to cities the *model* chose — a user who names Leh and Kanyakumari means it.
MAX_SPREAD_KM = 900

#: Wikivoyage's listing kinds → the itinerary's semantic kinds. This mapping is a fact about
#: the listing, so it is applied in code; asking the model to classify what it just looked up
#: is an invitation to disagree with the corpus.
KIND_FROM_LISTING = {
    "see": "sight",
    "do": "experience",
    "eat": "food",
    "drink": "food",
    "sleep": "lodging",
    "buy": "experience",
}


class ResearchFailed(RuntimeError):
    """Research could not ground enough of a plan to hand on.

    Raised rather than papered over: an itinerary built on two findings for a city is worse
    than an honest failure, because it looks exactly like a real one.
    """


class _Pick(BaseModel):
    """A *reference* to a corpus listing, plus the judgment only a model can add.

    Note what is absent: cost, lat, lon, source, kind. Those are all facts of the listing,
    and they are read from it in `_ground()`. The model cannot invent what it is never
    asked for.
    """

    city: str
    #: Exactly as the corpus names it. A near-miss ("Amber Palace Fort") is dropped, not
    #: fuzzy-matched — a fuzzy match here would quietly bless a hallucination.
    name: str
    priority: Priority
    crowd_level: CrowdLevel
    why_it_fits: str


class _Research(BaseModel):
    cities: list[str] = Field(default_factory=list)
    findings: list[_Pick] = Field(default_factory=list)


def research(
    constraints: TripConstraints,
    *,
    llm: LLM,
    corpus: Corpus,
    allow_web: bool = True,
    feedback: str | None = None,
) -> list[Finding]:
    allowed = constraints.cities or _candidates(constraints, corpus)
    if not allowed:
        raise ResearchFailed(
            f"No city in {constraints.region!r} has enough corpus coverage to plan a day in."
        )

    tools: list[Tool | ServerTool] = _corpus_tools(corpus, constraints.traveler_type)
    if allow_web:
        tools.append(web_search())

    picked = llm.complete(
        system=PROMPT,
        user=_brief(constraints, allowed, corpus, feedback),
        schema=_Research,
        tools=tools,
    )

    cities = _chosen_cities(picked, constraints, allowed, corpus)
    findings, demoted = _ground(picked.findings, cities, corpus, constraints)
    _require_enough(findings, cities, demoted)

    log.info(
        "research: %d finding(s) across %s", len(findings), ", ".join(cities)
    )
    return findings


# -- what the model is given ---------------------------------------------------


def _candidates(constraints: TripConstraints, corpus: Corpus) -> list[str]:
    """The shortlist for a region-only request ("5 days in Kerala").

    Coverage first, because it is the one thing the model cannot see and the one thing that
    decides whether a day in this city is real or invented. It still *chooses* — a city with
    900 listings is not automatically right for someone who came for backwaters.
    """
    if not constraints.region:
        return []
    cities = corpus.cities_in(constraints.region)
    cities.sort(key=lambda c: sum(corpus.coverage(c).values()), reverse=True)
    return cities[:CANDIDATE_CITIES]


def _brief(
    constraints: TripConstraints,
    allowed: list[str],
    corpus: Corpus,
    feedback: str | None = None,
) -> str:
    lines = [
        "## The trip",
        f"- Region: {constraints.region or '—'}",
        f"- Duration: {constraints.duration_days or 'unstated'} day(s)",
        f"- Budget: ₹{constraints.budget_inr:,.0f}" if constraints.budget_inr else "- Budget: unstated",
        f"- Traveller: {constraints.traveler_type}",
        f"- Loves: {', '.join(constraints.preferences) or '—'}",
        f"- Wants to avoid: {', '.join(constraints.avoidances) or '—'}",
        "",
    ]

    if constraints.cities:
        lines += [
            "## Cities (the traveller named these — use exactly these, all of them)",
            *(f"- {c} — corpus coverage: {_coverage_line(corpus, c)}" for c in allowed),
        ]
    else:
        suggested = _suggest_city_count(constraints.duration_days)
        lines += [
            "## Candidate cities (the traveller named a region, not cities — you choose)",
            f"Choose about **{suggested}**, from this list only. Coverage is what the corpus",
            "actually knows about each; a thin city cannot fill a day.",
            "",
            *(f"- {c} — {_coverage_line(corpus, c)}" for c in allowed),
        ]

    if feedback:
        lines += ["", "## The reviewer rejected your last set of picks", "", feedback, ""]

    lines += [
        "",
        f"Return at least {MIN_MUST_DO} `must_do` and {MIN_NICE_TO_HAVE} `nice_to_have` "
        "per city you commit to, every one of them a listing you found with `find_listings`.",
    ]
    return "\n".join(lines)


def _coverage_line(corpus: Corpus, city: str) -> str:
    counts = corpus.coverage(city)
    if not counts:
        return "nothing at all"
    return ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items(), key=lambda kv: -kv[1]))


def _suggest_city_count(duration_days: int | None) -> int:
    """Roughly a city every two days, and never more than four — each hop costs most of a
    day, so a 5-day, 4-city trip is mostly railway platforms."""
    if not duration_days:
        return 2
    return max(1, min(4, duration_days // 2))


def _corpus_tools(corpus: Corpus, traveler: str) -> list[Tool | ServerTool]:
    def find_listings(city: str, kind: str = "", query: str = "", limit: int = 12) -> list[dict]:
        listings = corpus.find(
            city, kind=kind or None, query=query, limit=min(limit, 20)
        )
        return [_summarize(l, traveler) for l in listings if l.kind != "other"]

    def city_coverage(city: str) -> dict:
        return {"city": city, "listings": corpus.coverage(city)}

    return [
        Tool(
            name="find_listings",
            description=(
                "Search the Wikivoyage corpus for real places in a city. This is the ONLY "
                "source of recommendations: a place that does not come back from here does "
                "not exist. Copy `name` exactly as returned."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["see", "do", "eat", "drink", "sleep", "buy"],
                        "description": "Omit to search all kinds.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Keywords, e.g. 'fort', 'street food', 'backwater'.",
                    },
                    "limit": {"type": "integer", "description": "Max results (≤20)."},
                },
                "required": ["city"],
            },
            run=find_listings,
        ),
        Tool(
            name="city_coverage",
            description=(
                "How many listings of each kind the corpus holds for a city. Check this "
                "before committing a day to a place: coverage is uneven, and a city we know "
                "six things about cannot fill one."
            ),
            input_schema={
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
            run=city_coverage,
        ),
    ]


def _summarize(listing: Listing, traveler: str) -> dict:
    """What the model needs to choose — and the price *it* will be costed at, so the two
    can never disagree.

    Kept lean on purpose. Every tool result is re-sent with every subsequent turn of the
    loop, so a fat payload is paid for a dozen times over: trimming the description and
    dropping the coordinates (which the model is not allowed to use anyway — geo.py does the
    distances) took a canonical run from $1.16 to well under the Phase 10 budget.
    """
    return {
        "name": listing.name,
        "kind": listing.kind,
        "cost_inr": listing.cost_for(traveler),
        "hours": listing.hours or None,
        "description": listing.description[:160],
    }


# -- what comes back, checked in code ------------------------------------------


def _chosen_cities(
    picked: _Research, constraints: TripConstraints, allowed: list[str], corpus: Corpus
) -> list[str]:
    """The model may only choose from the shortlist, and a shortlist it chose from must
    hang together geographically."""
    permitted = {c.casefold(): c for c in allowed}
    cities: list[str] = []
    for name in picked.cities:
        title = permitted.get((corpus.resolve(name) or name).casefold())
        if title is None:
            log.warning("research proposed %r, which was not on offer — dropped", name)
        elif title not in cities:
            cities.append(title)

    if constraints.cities:
        # The traveller named them; they are not the model's to trim.
        return list(constraints.cities)
    if not cities:
        raise ResearchFailed(
            f"research chose no city from the {len(allowed)} offered in {constraints.region!r}"
        )
    _require_reachable(cities, corpus)
    return cities


def _require_reachable(cities: list[str], corpus: Corpus) -> None:
    for a in cities:
        for b in cities:
            hop = corpus.intercity(a, b)
            if hop and hop["distance_km"] > MAX_SPREAD_KM:
                raise ResearchFailed(
                    f"research chose {a} and {b}, {hop['distance_km']:,} km apart — "
                    "that is a transit itinerary, not a trip. Pick a tighter cluster."
                )


def _ground(
    picks: list[_Pick], cities: list[str], corpus: Corpus, constraints: TripConstraints
) -> tuple[list[Finding], set[str]]:
    """Turn each reference into a Finding *from the listing*. Anything that doesn't
    round-trip is dropped here, loudly, rather than shipped for the reviewer to catch.

    Also returns the names demoted for crowding — `_require_enough` needs to tell "the model
    found nothing here" apart from "the model found it and the traveller's own avoidance
    moved it down a rank".
    """
    wanted = {c.casefold(): c for c in cities}
    findings: list[Finding] = []
    demoted: set[str] = set()

    for pick in picks:
        city = wanted.get((corpus.resolve(pick.city) or pick.city).casefold()) or _city_of(
            pick.name, cities, corpus
        )
        if city is None:
            log.warning("dropped %r: %s is not a city of this trip", pick.name, pick.city)
            continue

        listing = corpus.listing(city, pick.name)
        if listing is None:
            log.warning("dropped %r (%s): no such listing in the corpus", pick.name, city)
            continue
        if listing.kind not in KIND_FROM_LISTING:
            # An untyped Wikivoyage listing is a consulate or a hospital as often as it is
            # a sight (Phase 1, trap 3). Not somewhere to send anyone.
            log.warning("dropped %r (%s): untyped listing, not a place to visit", pick.name, city)
            continue

        priority = pick.priority
        if priority == "must_do" and pick.crowd_level == "high" and _hates_crowds(constraints):
            # The prompt forbids this; the code enforces it. The traveller's one stated
            # avoidance does not get to be overruled by the model's enthusiasm.
            log.warning(
                "demoted %r to nice_to_have: crowd_level=high contradicts %r",
                pick.name,
                constraints.avoidances,
            )
            priority = "nice_to_have"
            demoted.add(listing.name)

        cost = listing.cost_for(constraints.traveler_type)
        if cost is None:
            # The corpus has no price. Zero here is not a guess at the fare — it is the
            # absence of one, and Budget reports it as missing rather than inventing it.
            cost = 0.0

        if constraints.preferences and not _cites_a_preference(pick.why_it_fits, constraints):
            log.warning("%r: why_it_fits cites no stated preference: %r", pick.name, pick.why_it_fits)

        findings.append(
            Finding(
                city=city,
                name=listing.name,
                kind=KIND_FROM_LISTING[listing.kind],
                priority=priority,
                crowd_level=pick.crowd_level,
                est_cost_inr=Decimal(str(round(cost))),
                lat=listing.lat,
                lon=listing.lon,
                why_it_fits=pick.why_it_fits,
                source=listing.source,
            )
        )
    return findings, demoted


def _city_of(name: str, cities: list[str], corpus: Corpus) -> str | None:
    """Recover a pick whose `city` field is wrong but whose *place* is real.

    Models occasionally put the place in the city slot ("city": "Jaswant Thada"). Dropping
    that costs the traveller a real Jodhpur listing over a clerical error, and one such slip
    can take a whole city below the minimum and fail the run.

    Recovery is only safe because it is still verified against the corpus: the name has to
    resolve to a listing in **exactly one** city of this trip. Two matches is a genuine
    ambiguity ("City Palace" exists in both Jaipur and Udaipur) and we will not guess — that
    is how a Udaipur palace ends up on a Jaipur day.
    """
    matches = [c for c in cities if corpus.listing(c, name) is not None]
    if len(matches) != 1:
        return None
    log.info("recovered %r: it is a listing in %s, not a city", name, matches[0])
    return matches[0]


def _hates_crowds(constraints: TripConstraints) -> bool:
    return any("crowd" in a.casefold() or "tourist trap" in a.casefold() for a in constraints.avoidances)


def _cites_a_preference(why: str, constraints: TripConstraints) -> bool:
    """Loose on purpose: "crowd exposure" cites "crowds", and a stricter match warned on
    text that was doing exactly what it was asked. This is a smoke alarm for a model that
    has stopped grounding its reasons at all, not a grader of prose."""
    said = why.casefold()
    stems = [
        w.rstrip("s")
        for phrase in (*constraints.preferences, *constraints.avoidances)
        for w in phrase.casefold().split()
        if len(w) > 3
    ]
    return any(stem in said for stem in stems)


#: Fewer listings than this matching a stated preference, and the city cannot honestly
#: deliver it. Deliberately set at *near-zero*, not at "enough": this is a check for absence,
#: and it is calibrated against the complaint Gemini actually made about the canonical plan —
#: street food is 0 in Udaipur and 0 in Jodhpur, and 2 in Jaipur, where the traveller really
#: does get taken for kachori and lassi.
#:
#: The reason it can only detect absence is that the corpus does not speak in preferences. It
#: writes "kachori", "chaat", "lassi" — never the phrase "street food". So a low count is
#: weak evidence of thinness, but a **zero** count is strong evidence of nothing there. Set
#: the bar where the evidence actually is, and don't cry wolf: a caveat on every plan is a
#: caveat nobody reads.
MIN_FOR_A_PREFERENCE = 2


def coverage_gaps(
    constraints: TripConstraints, cities: list[str], corpus: Corpus
) -> list[str]:
    """Where the corpus cannot deliver what the traveller asked for. **Pure Python.**

    This exists because of a failure the revision loop could not fix and kept paying to
    retry. The canonical request asks for street food; Udaipur's and Jodhpur's `eat` listings
    are thin, so Research picked a sit-down thali hall because there was little else, and
    Gemini correctly failed `matches_stated_interests`. Re-running Research against material
    that does not exist produces the same plan, at ~$0.23 a go.

    **A coverage limit is not a planning error, and no revision fixes one.** The honest
    answer is to say so — up front, in the summary the traveller reads — and the only way to
    say it is to know it, in code, before the model is ever asked.
    """
    gaps: list[str] = []
    for preference in constraints.preferences:
        thin = [
            f"{city} ({n})"
            for city in cities
            if (n := _listings_matching(preference, city, corpus)) < MIN_FOR_A_PREFERENCE
        ]
        if thin:
            gaps.append(
                f"{preference}: the corpus knows of almost nothing matching this in "
                + ", ".join(thin)
                + " — this trip will be thinner on it there than the traveller asked for"
            )
    return gaps


def _listings_matching(preference: str, city: str, corpus: Corpus) -> int:
    """How many of a city's listings actually answer this preference.

    Not `corpus.find(query=...)`, and the difference is the whole point. `find()` ranks by
    *any* term hit, unstemmed — so "forts" never matches "Mehrangarh **Fort**" (plural), while
    "street food" matches anything containing "street" *or* "food", including an address on a
    street. Run naively it reported Jodhpur as having **zero forts**, which is close to the
    most wrong a statement about Jodhpur can be.

    So: stem each term, and require *all* of them. "street food" then means street *and* food,
    and "forts" finds the fort.
    """
    stems = [w.rstrip("s") for w in re.split(r"\W+", preference.lower()) if len(w) > 3]
    if not stems:
        return MIN_FOR_A_PREFERENCE  # nothing to look for; not evidence of a gap

    listings = corpus.find(city, limit=2000)
    return sum(
        all(stem in f"{l.name} {l.description}".lower() for stem in stems) for l in listings
    )


def _require_enough(
    findings: list[Finding], cities: list[str], demoted: set[str] | None = None
) -> None:
    """Enough grounded material to plan a real day in each city.

    A finding demoted for crowding still counts as an anchor. Found live, on Jodhpur: its
    headline sight is Mehrangarh Fort, which is genuinely crowded — so the demotion rule
    moved it to `nice_to_have`, that took Jodhpur under the `must_do` minimum, and the whole
    trip failed for want of material it had actually found.

    The two rules were measuring different things and only one of them knew it. This minimum
    exists to prove the corpus *has* enough here to fill a day; the demotion is a statement
    about what the traveller wants, not about what exists. Mehrangarh is still on the plan
    and still gets visited — it is simply not sold as unmissable.
    """
    demoted = demoted or set()
    thin: list[str] = []
    for city in cities:
        here = [f for f in findings if f.city.casefold() == city.casefold()]
        must = sum(f.priority == "must_do" or f.name in demoted for f in here)
        nice = sum(f.priority == "nice_to_have" for f in here)
        if must < MIN_MUST_DO or nice < MIN_NICE_TO_HAVE:
            thin.append(f"{city} ({must} must_do, {nice} nice_to_have)")

    if thin:
        raise ResearchFailed(
            f"too little grounded material to plan: {'; '.join(thin)} — "
            f"each city needs ≥{MIN_MUST_DO} must_do and ≥{MIN_NICE_TO_HAVE} nice_to_have. "
            "Either the corpus is thin here or the picks did not resolve to listings."
        )
