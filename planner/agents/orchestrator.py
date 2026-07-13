"""The Orchestrator. Phase 5 builds its first job: free text → `TripConstraints`.

The division of labour here is the whole design:

- **The LLM reads.** It extracts what the traveller wrote — the number, the currency
  symbol, the city names as typed, what they said they love and hate.
- **Python decides.** Currency conversion, alias resolution, route expansion, corpus
  validation, and the foreigner inference all happen in code, against pinned data.

A model asked to convert $700 will multiply by a rate it half-remembers, and the answer
will look exactly like a correct one. A model asked whether "Bombay" is in the corpus will
say yes. Neither is a judgment call, so neither is the model's to make.

The failure this file exists to prevent: a mis-parse is **invisible to every downstream
agent**, because they see only `TripConstraints` and never the request. That is why Review
gets the raw string (architecture.md §4) — and why nothing here is allowed to guess.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field

from planner.llm.base import LLM
from planner.models import BudgetPlan, DayPlan, Finding, Itinerary, TripConstraints
from planner.tools import aliases
from planner.tools.corpus import Corpus
from planner.tools.fx import to_inr

log = logging.getLogger("planner.agents.orchestrator")

_PROMPTS = Path(__file__).resolve().parents[2] / "prompts"
PARSE_PROMPT = (_PROMPTS / "orchestrator.parse.md").read_text(encoding="utf-8")
SYNTHESIZE_PROMPT = (_PROMPTS / "orchestrator.synthesize.md").read_text(encoding="utf-8")


class UnknownDestination(ValueError):
    """A place that is not in the corpus. Raised loudly, naming what *is* available.

    The alternative is planning a trip to somewhere we know nothing about, which produces
    a confident, complete, entirely fictional itinerary — the worst output this system
    could give.
    """


class _Extraction(BaseModel):
    """What the model is allowed to report: the request, as written. No conversions, no
    choices, no inferences — those are all below, in Python."""

    duration_days: int | None = Field(default=None, ge=1, le=60)
    budget_amount: Decimal | None = Field(default=None, gt=0)
    budget_currency: str | None = None
    cities: list[str] = Field(default_factory=list)
    region: str | None = None
    preferences: list[str] = Field(default_factory=list)
    avoidances: list[str] = Field(default_factory=list)
    unstated: list[str] = Field(default_factory=list)


def parse(raw_request: str, *, llm: LLM, corpus: Corpus) -> TripConstraints:
    extracted = llm.complete(
        system=PARSE_PROMPT, user=raw_request, schema=_Extraction, tools=None
    )

    unstated = list(extracted.unstated)
    region, cities = _resolve_destination(extracted, corpus, unstated)
    budget_inr, currency_note, traveler = _resolve_money(extracted, unstated)

    constraints = TripConstraints(
        region=region,
        duration_days=extracted.duration_days,
        cities=cities,
        budget_inr=budget_inr,
        currency_note=currency_note,
        traveler_type=traveler,
        preferences=extracted.preferences,
        avoidances=extracted.avoidances,
        unstated=_note_whats_missing(extracted, unstated),
    )
    log.info(
        "parsed: %s | %s days | ₹%s | %s",
        constraints.region or ", ".join(constraints.cities),
        constraints.duration_days,
        constraints.budget_inr,
        constraints.traveler_type,
    )
    return constraints


# -- destination --------------------------------------------------------------


def _resolve_destination(
    extracted: _Extraction, corpus: Corpus, unstated: list[str]
) -> tuple[str | None, list[str]]:
    """Aliases, then routes, then the corpus. Anything the corpus doesn't know is fatal."""
    cities: list[str] = []
    region = extracted.region

    # "Golden Triangle" is three cities wearing one name. Expand before validating, or
    # the corpus lookup fails on a destination that is perfectly real.
    if region and (route := aliases.expand_route(region)):
        cities.extend(route)
        region = None

    cities.extend(extracted.cities)

    resolved: list[str] = []
    unknown: list[str] = []
    for city in cities:
        title = corpus.resolve(aliases.canonical_city(city))
        if title is None:
            unknown.append(city)
        elif title not in resolved:
            resolved.append(title)

    if region:
        region = aliases.canonical_region(region)
        # "India" is the whole corpus, not a region to plan against — it's a request with
        # no destination yet, which is a question, not an error.
        if region.casefold() != "india" and corpus.resolve(region) is None:
            unknown.append(region)

    if unknown:
        raise UnknownDestination(
            f"Not in the corpus: {', '.join(unknown)}. "
            f"This planner covers India only, from a Wikivoyage crawl of "
            f"{len(corpus.places):,} places. "
            f"Try a region such as {', '.join(sorted(corpus.regions)[:3])}, "
            "or name Indian cities directly."
        )

    if region and region.casefold() == "india" and not resolved:
        unstated.append("which region of India")

    return region, resolved


# -- money --------------------------------------------------------------------


def _resolve_money(
    extracted: _Extraction, unstated: list[str]
) -> tuple[Decimal | None, str | None, str]:
    """Convert once, here, and record what the user actually said.

    The `traveler_type` inference is the consequential bit: a budget in dollars almost
    certainly means a foreign passport, and a foreigner pays ~5× at every monument in
    India (Amber Fort: ₹500, not ₹100). Getting it wrong understates the activities
    budget fivefold and **nothing downstream catches it**. So we infer — and, because it
    is an inference and not a fact, we say so in `unstated`.
    """
    if extracted.budget_amount is None or not extracted.budget_currency:
        return None, None, "resident"

    converted = to_inr(extracted.budget_amount, extracted.budget_currency)
    traveler = "foreigner" if converted.implies_foreigner else "resident"
    if converted.implies_foreigner:
        unstated.append(
            "traveller's nationality — assumed foreign, because the budget is in "
            f"{extracted.budget_currency}; this applies foreigner ticket rates, which are "
            "~5x resident rates at Indian monuments"
        )
    return converted.inr, converted.note, traveler


def _note_whats_missing(extracted: _Extraction, unstated: list[str]) -> list[str]:
    """A safety net under the prompt. The model is told to populate `unstated`; if it
    forgets, the absence of a budget is still an absence, and the user still has to be
    asked for it."""
    out = list(unstated)
    if extracted.duration_days is None and not _mentions(out, "length", "duration", "days"):
        out.append("trip length")
    if extracted.budget_amount is None and not _mentions(out, "budget"):
        out.append("budget")
    return out


def _mentions(items: list[str], *terms: str) -> bool:
    return any(t in i.casefold() for i in items for t in terms)


# -- synthesis: the Orchestrator is the single writer --------------------------


class _Summary(BaseModel):
    """All the model is trusted with at the end: prose.

    Note what is absent — days, prices, places. Those are already decided, and handing them
    back to a model to "assemble" is handing it an opportunity to drop a day, round a total,
    or add a restaurant that exists nowhere in the corpus. The Itinerary is built in Python
    from the artifacts the three agents produced; the model writes the paragraph on top.
    """

    summary: str = Field(min_length=1)


def synthesize(
    constraints: TripConstraints,
    findings: list[Finding],
    days: list[DayPlan],
    budget: BudgetPlan,
    *,
    llm: LLM,
    feedback: str | None = None,
    gaps: list[str] | None = None,
) -> Itinerary:
    """`Findings + DayPlans + BudgetPlan` → the artifact the traveller receives.

    The single writer (architecture.md §4). Research proposes places, Budget proposes swaps,
    and neither of them edits anything — this is the one function that assembles the result,
    which is why nothing upstream needs to coordinate with anything else upstream.

    `gaps` are the things the corpus cannot deliver (`research.coverage_gaps`). They become
    `caveats` on the itinerary whether or not the plan passes review, because a coverage limit
    is true regardless of how good the plan is — and a traveller who is told "street food is
    thin in Jodhpur" can plan around it, while one who is quietly given a thali hall cannot.
    """
    if not days:
        raise ValueError("cannot synthesize an itinerary with no days")

    written = llm.complete(
        system=SYNTHESIZE_PROMPT,
        user=_synthesis_brief(constraints, findings, days, budget, feedback, gaps or []),
        schema=_Summary,
        tools=None,
    )
    return Itinerary(
        constraints=constraints,
        days=days,
        budget=budget,
        summary=written.summary.strip(),
        caveats=list(gaps or []),
    )


def _synthesis_brief(
    constraints: TripConstraints,
    findings: list[Finding],
    days: list[DayPlan],
    budget: BudgetPlan,
    feedback: str | None,
    gaps: list[str],
) -> str:
    lines = [
        "## What they asked for",
        f"- {constraints.duration_days} days, ₹{constraints.budget_inr:,.0f}"
        if constraints.budget_inr
        else f"- {constraints.duration_days} days, no budget stated",
        f"- Traveller: {constraints.traveler_type}",
        f"- Loves: {', '.join(constraints.preferences) or '—'}",
        f"- Wants to avoid: {', '.join(constraints.avoidances) or '—'}",
        "",
        "## The plan, as built",
        "",
    ]

    for day in days:
        hop = day.intercity_transit
        if hop:
            lines.append(
                f"- *(travel: {hop.origin} → {hop.dest} by {hop.mode.replace('_', ' ')}, "
                f"{hop.duration_minutes // 60}h"
                + (", overnight — no hotel that night)*" if hop.overnight else ")*")
            )
        lines.append(f"**Day {day.day} — {day.city}** (sleeping in {day.lodging_area})")
        for block in day.blocks:
            f = block.finding
            lines.append(
                f"  - {block.time_of_day}: {f.name} [{f.priority}, crowds: {f.crowd_level}]"
                f" — {f.why_it_fits}"
            )
        lines.append("")

    lines += [
        "## What it costs",
        f"- Stay ₹{budget.stay:,.0f} · Transport ₹{budget.transport:,.0f} · "
        f"Food ₹{budget.food:,.0f} · Activities ₹{budget.activities:,.0f}",
        f"- **Total ₹{budget.total:,.0f}**"
        + (" — **OVER BUDGET**" if budget.over_budget else ""),
        f"- Not included: {'; '.join(budget.excludes)}" if budget.excludes else "",
        "",
    ]

    if budget.swaps:
        # The trade-offs the traveller is owed an explanation of. A saving made silently is
        # a worse trip they were never told they were given.
        lines += ["## Savings taken to make it fit — say what these cost them", ""]
        lines += [
            f"- {s.drop} → {s.add} (saves ₹{s.saves_inr:,.0f}): {s.rationale}"
            for s in budget.swaps
        ]
        lines.append("")

    if gaps:
        # The traveller asked for something the corpus barely knows about. This is not a
        # failure of the plan and no revision fixes it — but it *is* the most useful thing
        # we can tell them, and they will otherwise find it out on arrival.
        lines += [
            "## What this trip cannot give them — SAY THIS PLAINLY, they asked for it",
            "",
            *(f"- {gap}" for gap in gaps),
            "",
        ]

    if budget.missing_prices:
        lines += ["## Uncosted — the corpus has no price for these. Say so.", ""]
        lines += [f"- {m}" for m in budget.missing_prices]
        lines.append("")

    dropped = [f.name for f in findings if f.name not in {b.finding.name for d in days for b in d.blocks}]
    if dropped:
        # Research found more than the days could hold. Worth a sentence: it is the honest
        # answer to "why isn't X on here", and it is the trade-off they most often ask about.
        lines += [
            "## Found, but didn't fit the days (mention only if it's a real trade-off)",
            "",
            f"- {', '.join(dropped)}",
            "",
        ]

    if feedback:
        lines += ["## The reviewer rejected your last summary", "", feedback, ""]

    lines.append(
        "Write the summary. Every place you name must appear above — you may not add one."
    )
    return "\n".join(line for line in lines if line is not None)
