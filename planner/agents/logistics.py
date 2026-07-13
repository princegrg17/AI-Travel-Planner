"""Logistics: `Findings` → `list[DayPlan]`. Sequencing, with real coordinates.

The same division of labour as Research, applied to a different question. The model decides
**what happens on which day** — which cluster is worth a morning, what to see before the
buses arrive, where to sleep. Python decides **everything that is a fact**: which sights are
near each other, how long the hop between them actually takes in that city's traffic, and
what a train between two cities costs and consumes.

That split is what makes the Phase 7 exit criterion assertable at all. "Every same-day pair
of findings is within a computed radius" is a hard check, not a judgment — but only because
the clustering was arithmetic in the first place (`tools/geo.py`). Had we asked an LLM to
eyeball what was near what, the check would be grading its own homework.

The prompt asks. The code enforces. Where they disagree, the code wins.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field

from planner.llm.base import LLM, Tool
from planner.models import (
    MAX_INTRACITY_TRANSIT_MIN,
    Block,
    DayPlan,
    Finding,
    TimeOfDay,
    Transit,
    TripConstraints,
)
from planner.tools import geo
from planner.tools.corpus import Corpus

log = logging.getLogger("planner.agents.logistics")

PROMPT = (Path(__file__).resolve().parents[2] / "prompts" / "logistics.md").read_text(
    encoding="utf-8"
)

#: `corpus.intercity()` describes a hop the way a traveller would; `Transit.mode` is an
#: enum. Mapped in code, so a model can never invent a fifth mode of transport.
MODE = {
    "taxi / auto-rickshaw": "taxi",
    "train (day) or road": "train",
    "overnight train": "overnight_train",
    "domestic flight": "flight",
}

#: A hop this long *is* the day. One block, or none — a 6-hour train does not leave room for
#: three sights, whatever the plan says. Overnight hops are exempt: that is the whole point
#: of them (see `_transit_for`).
DAY_EATING_HOURS = 5.0
MAX_BLOCKS_PER_DAY = 3


class LogisticsFailed(RuntimeError):
    """The sequencing violated a rule that code, not taste, decides.

    Raised rather than repaired: a day silently trimmed to fit the transit cap is a day the
    traveller was never told they lost. Phase 9's revision loop is where this gets fixed,
    with the reason attached.
    """


class _Block(BaseModel):
    time_of_day: TimeOfDay
    #: Exactly as the finding was given. Travel minutes are absent on purpose — they are
    #: computed from the coordinates, so the model is never in a position to be optimistic.
    finding: str
    note: str | None = None


class _Day(BaseModel):
    day: int = Field(ge=1)
    city: str
    lodging_area: str
    #: Capped in the schema, not just the prompt: a fourth block comes back as a validation
    #: error the model is shown and fixes, rather than as a dead run three agents deep.
    blocks: list[_Block] = Field(default_factory=list, max_length=MAX_BLOCKS_PER_DAY)


class _Plan(BaseModel):
    days: list[_Day] = Field(default_factory=list)


def plan_days(
    constraints: TripConstraints,
    findings: list[Finding],
    *,
    llm: LLM,
    corpus: Corpus,
    feedback: str | None = None,
) -> list[DayPlan]:
    if not constraints.duration_days:
        raise LogisticsFailed("cannot sequence a trip of unstated length")
    if not findings:
        raise LogisticsFailed("nothing to sequence: Research returned no findings")

    cities = _cities(findings)
    drafted = llm.complete(
        system=PROMPT,
        user=_brief(constraints, findings, cities, corpus, feedback),
        schema=_Plan,
        tools=[_hops_tool(corpus)],
    )

    days = _build(drafted, findings, cities, corpus)
    _validate(days, constraints, cities)

    log.info(
        "logistics: %d day(s), %d hop(s), %d min peak local transit",
        len(days),
        sum(1 for d in days if d.intercity_transit),
        max((d.transit_minutes for d in days), default=0),
    )
    return days


# -- the brief: clusters, distances, hops — all precomputed --------------------


def _cities(findings: list[Finding]) -> list[str]:
    """In the order Research found them — a stable starting route, which the model may
    reorder but which keeps the brief deterministic."""
    seen: list[str] = []
    for f in findings:
        if f.city not in seen:
            seen.append(f.city)
    return seen


def _brief(
    constraints: TripConstraints,
    findings: list[Finding],
    cities: list[str],
    corpus: Corpus,
    feedback: str | None,
) -> str:
    lines = [
        "## The trip",
        f"- {constraints.duration_days} days, {len(cities)} cities: {', '.join(cities)}",
        f"- Loves: {', '.join(constraints.preferences) or '—'}",
        f"- Wants to avoid: {', '.join(constraints.avoidances) or '—'}",
        f"- Hard cap: {MAX_INTRACITY_TRANSIT_MIN} min of local transit per day, "
        f"{MAX_BLOCKS_PER_DAY} blocks per day.",
        "",
    ]

    for city in cities:
        here = [f for f in findings if f.city == city]
        lines += [
            f"## {city} — traffic moves at ~{geo.city_kmph(city):.0f} km/h here",
            "",
        ]
        for i, group in enumerate(geo.cluster(here), start=1):
            spread = geo.spread_km(group)
            geocoded = all(f.lat is not None for f in group)
            label = (
                f"Cluster {i} — {len(group)} place(s), {spread:.1f} km across"
                if geocoded
                else f"Cluster {i} — {len(group)} place(s), location unknown "
                "(assume a cross-town hop)"
            )
            lines.append(f"**{label}**")
            for f in group:
                lines.append(
                    f"- {f.name} [{f.kind}, {f.priority}, crowds: {f.crowd_level}]"
                    + (f" — hours: {_hours(corpus, f)}" if _hours(corpus, f) else "")
                    + f" — {f.why_it_fits}"
                )
            lines.append("")

    if len(cities) > 1:
        lines += ["## The hops between them (computed — do not estimate)", ""]
        for a, b in zip(cities, cities[1:]):
            lines.append(f"- {_hop_line(corpus, a, b)}")
        lines.append("")
        lines.append(
            "You may reorder the cities; call `intercity_hop` for any pair not listed above."
        )
        lines.append("")

    if feedback:
        lines += ["## The reviewer rejected your last attempt", "", feedback, ""]

    lines.append(
        f"Return exactly {constraints.duration_days} days, numbered 1..{constraints.duration_days}, "
        f"covering every city, each block naming one of the places above."
    )
    return "\n".join(lines)


def _hours(corpus: Corpus, f: Finding) -> str:
    listing = corpus.listing(f.city, f.name)
    return listing.hours if listing and listing.hours else ""


def _hop_line(corpus: Corpus, a: str, b: str) -> str:
    hop = corpus.intercity(a, b)
    if not hop:
        return f"{a} → {b}: unknown (no coordinates)"

    if hop["overnight"]:
        verdict = (
            " — **overnight: they board the evening BEFORE and wake up there. The hop is "
            "attached to the ARRIVAL day, which is a full day in the new city — do not write "
            "a note about boarding a train on it.**"
        )
    elif hop["hours"] >= DAY_EATING_HOURS:
        # Live, the model gave a 5.8h daytime train three sights on the arrival day. Saying
        # "a day hop eats its day" in the prompt was not enough; the consequence has to be
        # attached to the specific hop, where it is being read.
        verdict = (
            f" — **this hop eats its day: {hop['hours']}h of travelling. "
            "Plan AT MOST 1 block on the arrival day, and it must be an EVENING block — "
            "they are on the train all morning and afternoon.**"
        )
    else:
        verdict = " — short hop; the arrival day can hold 2 blocks."
    return f"{a} → {b}: {hop['distance_km']:,} km, {hop['mode']}, ~{hop['hours']}h{verdict}"


def _hops_tool(corpus: Corpus) -> Tool:
    def intercity_hop(origin: str, dest: str) -> dict:
        return corpus.intercity(origin, dest) or {"error": f"no route known {origin}→{dest}"}

    return Tool(
        name="intercity_hop",
        description=(
            "Distance, mode and duration between two Indian cities, computed from the "
            "corpus. Use this instead of estimating — a hop you guess at is a day you lose."
        ),
        input_schema={
            "type": "object",
            "properties": {"origin": {"type": "string"}, "dest": {"type": "string"}},
            "required": ["origin", "dest"],
        },
        run=intercity_hop,
    )


# -- what comes back: the facts are recomputed, not accepted -------------------


def _build(
    drafted: _Plan, findings: list[Finding], cities: list[str], corpus: Corpus
) -> list[DayPlan]:
    by_name = {(f.city.casefold(), f.name.casefold()): f for f in findings}
    known = {c.casefold(): c for c in cities}
    days: list[DayPlan] = []

    for draft in sorted(drafted.days, key=lambda d: d.day):
        city = known.get(draft.city.casefold())
        if city is None:
            raise LogisticsFailed(
                f"day {draft.day} is set in {draft.city!r}, which is not a city of this trip"
            )

        chosen: list[Finding] = []
        notes: list[str | None] = []
        for block in _ordered(draft.blocks):
            finding = by_name.get((city.casefold(), block.finding.casefold()))
            if finding is None:
                # Logistics may only sequence what Research grounded. A name that isn't in
                # the list is either a typo or an invention, and the corpus gate is not
                # reopened here to find out which.
                raise LogisticsFailed(
                    f"day {draft.day}: {block.finding!r} is not among the findings for {city}"
                )
            chosen.append(finding)
            notes.append(block.note)

        # The one number the model was never asked for, computed from real coordinates at
        # this city's real traffic speed.
        minutes = geo.leg_minutes(city, chosen)
        blocks = [
            Block(
                time_of_day=b.time_of_day,
                finding=f,
                travel_minutes=m,
                note=n,
            )
            for b, f, m, n in zip(_ordered(draft.blocks), chosen, minutes, notes)
        ]

        previous = days[-1].city if days else None
        days.append(
            DayPlan(
                day=draft.day,
                city=city,
                lodging_area=draft.lodging_area,
                blocks=blocks,
                intercity_transit=_transit_for(previous, city, corpus),
            )
        )
    return days


_ORDER: dict[TimeOfDay, int] = {"morning": 0, "afternoon": 1, "evening": 2}


def _ordered(blocks: list[_Block]) -> list[_Block]:
    """Chronological, whatever order they came back in — the travel legs are computed from
    the sequence, so a day listed out of order would be costed as a day spent zigzagging."""
    return sorted(blocks, key=lambda b: _ORDER[b.time_of_day])


def _transit_for(previous: str | None, city: str, corpus: Corpus) -> Transit | None:
    if previous is None or previous == city:
        return None
    hop = corpus.intercity(previous, city)
    if hop is None:
        raise LogisticsFailed(f"no route known between {previous} and {city}")

    mode = MODE.get(hop["mode"], "train")
    return Transit(
        origin=previous,
        dest=city,
        mode=mode,
        duration_minutes=round(hop["hours"] * 60),
        cost_inr=Decimal(str(hop["est_cost_inr"])),
        overnight=bool(hop["overnight"]),
        note=(
            # Load-bearing, and the reason overnight hops are exempt from the day-eating
            # rule below: they are travelled while asleep, so they cost neither a hotel
            # night nor a day of the trip.
            #
            # The tense matters, and Gemini caught it: the hop is attached to the day you
            # ARRIVE, so a note reading "board after dinner, arrive next morning" describes
            # boarding on the very day the traveller is already sightseeing in the new city.
            # The plan was right and the sentence was impossible. Write it from the arrival
            # day, which is the day it is attached to.
            f"You boarded the overnight train in {previous} the previous evening and arrive "
            "this morning — no hotel was needed for that night, and today is a full day."
            if hop["overnight"]
            else f"{hop['distance_km']:,} km by {hop['mode']}, ~{hop['hours']}h."
        ),
    )


# -- the code enforces what the prompt asked -----------------------------------


def _validate(days: list[DayPlan], constraints: TripConstraints, cities: list[str]) -> None:
    problems: list[str] = []

    if len(days) != constraints.duration_days:
        problems.append(f"{len(days)} days planned for a {constraints.duration_days}-day trip")
    if [d.day for d in days] != list(range(1, len(days) + 1)):
        problems.append(f"days are not 1..{len(days)}: {[d.day for d in days]}")

    planned = {d.city for d in days}
    if missing := [c for c in cities if c not in planned]:
        problems.append(f"cities with findings but no days: {missing}")

    for day in days:
        slots = [b.time_of_day for b in day.blocks]
        if len(set(slots)) != len(slots):
            # Live, this produced a day with two mornings and no evening. Each slot is a
            # real span of hours; two things in it is a double-booking, not a full day.
            problems.append(f"day {day.day} double-books a time slot: {slots}")

        if day.transit_minutes > MAX_INTRACITY_TRANSIT_MIN:
            problems.append(
                f"day {day.day} ({day.city}) spends {day.transit_minutes} min in local "
                f"transit, over the {MAX_INTRACITY_TRANSIT_MIN} min cap — its sights are "
                "spread across clusters"
            )
        if len(day.blocks) > MAX_BLOCKS_PER_DAY:
            problems.append(f"day {day.day} has {len(day.blocks)} blocks, over {MAX_BLOCKS_PER_DAY}")

        spread = geo.spread_km([b.finding for b in day.blocks])
        if spread > geo.MAX_SAME_DAY_SPREAD_KM:
            problems.append(
                f"day {day.day} ({day.city}) spans {spread:.1f} km, over the "
                f"{geo.MAX_SAME_DAY_SPREAD_KM:.0f} km same-day limit — that is two days' "
                "worth of geography in one"
            )

        hop = day.intercity_transit
        if hop and not hop.overnight and hop.duration_minutes / 60 >= DAY_EATING_HOURS:
            # The hop *is* the day. An overnight train is exempt, which is precisely why it
            # is worth preferring.
            if len(day.blocks) > 1:
                problems.append(
                    f"day {day.day} travels {hop.origin}→{hop.dest} for "
                    f"{hop.duration_minutes / 60:.1f}h and still plans {len(day.blocks)} "
                    "blocks — that day is mostly a train"
                )
            # ...and the one block it *is* allowed cannot be in the morning. Caught live, by
            # Gemini: a 5.8h Udaipur→Jodhpur train and Ghanta Ghar at 09:00 on the same day.
            # The block cap was satisfied and every number was self-consistent — the plan was
            # simply impossible, because you cannot be on a morning train and at a sight the
            # same morning. Capping how *much* a travel day holds says nothing about *when*.
            if early := [b.time_of_day for b in day.blocks if b.time_of_day == "morning"]:
                problems.append(
                    f"day {day.day} spends {hop.duration_minutes / 60:.1f}h on a train from "
                    f"{hop.origin} and still plans a {early[0]} block — they are on the train "
                    "then; a day-eating hop arrives in the evening at best"
                )

    visits = [d.city for d in days]
    revisited = [c for c in set(visits) if _is_split(visits, c)]
    if revisited:
        problems.append(f"the route backtracks — returns to {revisited} after leaving")

    if problems:
        raise LogisticsFailed("; ".join(problems))


def _is_split(visits: list[str], city: str) -> bool:
    """True if the trip leaves a city and comes back. Every return trip is a hop, and every
    hop is most of a day."""
    first, last = visits.index(city), len(visits) - 1 - visits[::-1].index(city)
    return any(v != city for v in visits[first : last + 1])
