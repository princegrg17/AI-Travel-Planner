"""Budget: what the trip costs, in ₹, **at this traveller's own rate**.

Two entry points, at two different moments (architecture.md §2):

- `envelope(constraints)` — *before* the plan exists. Per-category caps, from the corpus's
  real medians, so Logistics is not sequencing a trip that was never affordable.
- `cost(constraints, days)` — *after* the draft exists. Real totals from the real listings
  on the plan, plus swaps when it doesn't fit.

The division of labour is the same one that runs through Research and Logistics, and here it
is at its sharpest: **the model does not produce a single number.** Every rupee in a
`BudgetPlan` is computed in Python from a corpus listing. The model is consulted for exactly
one thing — *which* of a set of computed savings to make when the plan is over budget — and
even then it may only choose from candidates that code generated and priced.

That is not fussiness about arithmetic. It is the only way the Phase 8 exit criterion can be
asserted at all: a foreigner's Amber Fort ticket contributes ₹500 rather than ₹100 because
`listing.cost_for("foreigner")` says so, not because a model was asked nicely and agreed.
An itinerary costed at the resident rate is *self-consistent at every step* — nothing
downstream catches it, and no reviewer reading the plan ever will.

Two rules that follow from the same principle:

- **Swaps are proposals, never edits.** Budget does not touch the itinerary; the Orchestrator
  is the single writer. `cost()` leaves its input untouched.
- **A missing price is reported, not guessed.** Where the corpus has no `sleep` prices for a
  city, that city goes in `missing_prices` and contributes nothing. An invented number
  silently corrupts every total above it, and it is invisible: it looks exactly like a real
  one.
"""

from __future__ import annotations

import logging
import statistics
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from pydantic import BaseModel, Field

from planner.llm.base import LLM
from planner.models import BudgetPlan, DayPlan, Itinerary, Swap, TripConstraints
from planner.tools import geo
from planner.tools.corpus import Corpus

log = logging.getLogger("planner.agents.budget")

PROMPT = (Path(__file__).resolve().parents[2] / "prompts" / "budget.md").read_text(
    encoding="utf-8"
)

#: Only these are ticketed. Food and lodging are costed from the city's medians, not from the
#: individual listing — a `food` block is a suggestion of where to eat, not a second dinner.
#: Costing it as an activity *and* as a meal charges the traveller twice for one plate.
PRICED_KINDS = {"sight", "experience"}

MEALS_PER_DAY = 3

#: ₹/km by auto-rickshaw — the same rate `corpus.intercity()` charges a short taxi hop, so
#: a 20 km day inside a city and a 20 km hop between two of them cost the same thing.
LOCAL_INR_PER_KM = Decimal("25")

#: Pre-plan only: Logistics hasn't run, so there are no real legs to cost yet. A day of three
#: sights in one cluster runs well under the 90-minute cap; an hour of autos is what a normal
#: day of it costs.
LOCAL_MINUTES_PER_DAY = 60

#: Pre-plan only: roughly two ticketed things a day, the rest being markets, streets and
#: eating. Enough to reserve for; not a promise of which two.
ACTIVITIES_PER_DAY = 2

#: How many cities to assume for a region-only request, when Research hasn't chosen yet.
#: Matches `research._suggest_city_count` — the envelope should be sized for the trip
#: Research is about to plan, not a different one.
_MAX_ENVELOPE_CITIES = 4

_RUPEE = Decimal("1")


class BudgetFailed(RuntimeError):
    """The trip cannot be costed at all — no cities, no days, or a duration nobody stated."""


def envelope(constraints: TripConstraints, *, corpus: Corpus) -> BudgetPlan:
    """Per-category caps, before a plan exists. Runs concurrently with Research (§2).

    Sized from the corpus's real medians rather than a hand-written band, then scaled to fit
    the budget if the median trip doesn't. Scaling down is not a fudge — it is the honest
    statement that this budget buys the cheaper end of what these cities actually offer, and
    it is what stops Logistics from sequencing a trip that was never affordable.
    """
    if not constraints.duration_days:
        raise BudgetFailed("cannot size a budget for a trip of unstated length")

    cities = _envelope_cities(constraints, corpus)
    if not cities:
        raise BudgetFailed(
            f"no city in {constraints.region!r} has listings to cost a trip against"
        )

    days = constraints.duration_days
    nights = max(days - 1, 0)
    missing: list[str] = []

    # Evenly across the cities, because which city gets which day is Logistics' call and it
    # hasn't made it yet. The medians differ (Mumbai ₹8,800/night, Jodhpur ₹500), so the
    # split matters and a single national average would be wrong everywhere.
    per_city_nights = _split(nights, len(cities))
    per_city_days = _split(days, len(cities))

    stay = _sum(
        _nights_cost(city, n, corpus, missing) for city, n in zip(cities, per_city_nights)
    )
    food = _sum(
        _food_cost(city, d, corpus, missing) for city, d in zip(cities, per_city_days)
    )
    transport = _hops_cost(cities, corpus) + _sum(
        _local_cost(city, LOCAL_MINUTES_PER_DAY * d) for city, d in zip(cities, per_city_days)
    )
    activities = _sum(
        _typical_ticket(city, constraints.traveler_type, corpus) * ACTIVITIES_PER_DAY * d
        for city, d in zip(cities, per_city_days)
    )

    plan = _plan(
        stay=stay,
        transport=transport,
        food=food,
        activities=activities,
        constraints=constraints,
        missing=missing,
    )
    if constraints.budget_inr and plan.total > constraints.budget_inr:
        # A cap that exceeds the budget is not a cap. Scale to fit and say what it means.
        log.info(
            "envelope: the median trip costs ₹%s against a ₹%s budget — caps scaled to the "
            "cheaper end of what %s actually offers",
            f"{plan.total:,.0f}",
            f"{constraints.budget_inr:,.0f}",
            ", ".join(cities),
        )
        plan = _scaled_to(plan, constraints.budget_inr)

    log.info(
        "envelope: stay ₹%s · transport ₹%s · food ₹%s · activities ₹%s = ₹%s",
        *(f"{v:,.0f}" for v in (plan.stay, plan.transport, plan.food, plan.activities, plan.total)),
    )
    return plan


def cost(
    constraints: TripConstraints,
    days: list[DayPlan],
    *,
    corpus: Corpus,
    llm: LLM | None = None,
    thrift: bool = False,
) -> BudgetPlan:
    """The real total for a real draft, and — if it doesn't fit — swaps that make it.

    Neither argument is mutated. `llm` is optional: without one, the swaps are chosen
    greedily in code, which is what the offline tests exercise. With one, Claude chooses
    *which* savings to make from the same computed candidates (see `prompts/budget.md`); the
    figures are identical either way.

    `thrift` is the revision loop **taking** the lodging and food swaps it was offered last
    time: the same trip, costed at the cheaper end of the same real listings (25th-percentile
    guesthouses, street-food prices). Proposing a saving that nothing can act on would make
    `swaps` decorative — this is the hand that acts on them, and it still changes no day and
    invents no number.
    """
    if not days:
        raise BudgetFailed("nothing to cost: the draft has no days")

    missing: list[str] = []
    stay = _stay_cost(days, corpus, missing, thrift)
    food = _sum(
        _food_cost(city, n, corpus, missing, thrift) for city, n in _days_per_city(days)
    )
    transport = _sum(d.intercity_transit.cost_inr for d in days if d.intercity_transit) + _sum(
        _local_cost(d.city, d.transit_minutes) for d in days
    )
    activities = _activities_cost(days, constraints.traveler_type, corpus, missing)

    plan = _plan(
        stay=stay,
        transport=transport,
        food=food,
        activities=activities,
        constraints=constraints,
        missing=missing,
    )
    if not plan.over_budget:
        log.info("cost: ₹%s, within budget", f"{plan.total:,.0f}")
        return plan

    overage = plan.total - (constraints.budget_inr or plan.total)
    swaps = _swaps(overage, constraints, days, corpus, llm, thrift)
    log.info(
        "cost: ₹%s, over by ₹%s — %d swap(s) saving ₹%s",
        f"{plan.total:,.0f}",
        f"{overage:,.0f}",
        len(swaps),
        f"{sum((s.saves_inr for s in swaps), Decimal(0)):,.0f}",
    )
    return plan.model_copy(update={"swaps": swaps})


def recost(itinerary: Itinerary, *, corpus: Corpus, llm: LLM | None = None) -> BudgetPlan:
    """`cost()` for an itinerary that already exists. Returns a new BudgetPlan; the
    itinerary passed in is not touched — Budget is not a writer."""
    return cost(itinerary.constraints, itinerary.days, corpus=corpus, llm=llm)


# -- the numbers, all of them from the corpus ----------------------------------


def _plan(
    *,
    stay: Decimal,
    transport: Decimal,
    food: Decimal,
    activities: Decimal,
    constraints: TripConstraints,
    missing: list[str],
) -> BudgetPlan:
    return BudgetPlan(
        stay=stay,
        transport=transport,
        food=food,
        activities=activities,
        total=stay + transport + food + activities,
        over_budget=bool(
            constraints.budget_inr and stay + transport + food + activities > constraints.budget_inr
        ),
        missing_prices=missing,
        excludes=_excludes(constraints),
    )


def _excludes(constraints: TripConstraints) -> list[str]:
    out = ["visas, travel insurance, and shopping"]
    if constraints.traveler_type == "foreigner":
        # Otherwise a traveller reads "₹60,000, all in" and assumes it flew them here. The
        # omission is invisible: every number under it is right.
        out.insert(0, "international airfare to and from India")
    return out


def _stay_cost(
    days: list[DayPlan], corpus: Corpus, missing: list[str], thrift: bool = False
) -> Decimal:
    """One night per day but the last — minus the nights spent on a train.

    `Transit.overnight` earns its keep here: an overnight train is a hotel night the
    traveller does not pay for, which is most of why it is worth preferring.
    """
    total = Decimal(0)
    for today, tomorrow in zip(days, days[1:]):
        hop = tomorrow.intercity_transit
        if hop and hop.overnight:
            continue  # slept on the train
        total += _nights_cost(today.city, 1, corpus, missing, thrift)
    return total


def _nights_cost(
    city: str, nights: int, corpus: Corpus, missing: list[str], thrift: bool = False
) -> Decimal:
    if nights <= 0:
        return Decimal(0)
    rate = corpus.nightly_rate(city, "budget" if thrift else "median")
    if rate is None:
        _note(missing, f"{city}: no priced hotel listings — {nights} night(s) uncosted")
        return Decimal(0)
    return _inr(rate) * nights


def _food_cost(
    city: str, days: int, corpus: Corpus, missing: list[str], thrift: bool = False
) -> Decimal:
    if days <= 0:
        return Decimal(0)
    meal = _cheap_meal(city, corpus) if thrift else corpus.meal_cost(city)
    if meal is None:
        _note(missing, f"{city}: no priced restaurant listings — {days} day(s) of meals uncosted")
        return Decimal(0)
    return _inr(meal) * MEALS_PER_DAY * days


def _local_cost(city: str, minutes: int) -> Decimal:
    """Autos and taxis inside a city, costed from the minutes Logistics actually computed —
    at that city's real traffic speed, so an hour in Delhi buys fewer km than an hour in
    Jodhpur, and costs less to cover."""
    km = Decimal(str(minutes / 60 * geo.city_kmph(city)))
    return _inr(km * LOCAL_INR_PER_KM)


def _hops_cost(cities: list[str], corpus: Corpus) -> Decimal:
    """Pre-plan: assume the cities are visited in the order given, once each — which is what
    Logistics is being asked to do anyway (no backtracking)."""
    total = Decimal(0)
    for a, b in zip(cities, cities[1:]):
        if hop := corpus.intercity(a, b):
            total += _inr(hop["est_cost_inr"])
    return total


def _activities_cost(
    days: list[DayPlan], traveler: str, corpus: Corpus, missing: list[str]
) -> Decimal:
    """Every ticket, priced from the listing at *this traveller's* rate — not from the number
    the Finding is carrying.

    Re-reading the corpus rather than summing `est_cost_inr` is the whole point. Research
    grounds each Finding's price from the same listing, so the two should agree — and if they
    ever don't, the corpus is right and the plan is wrong. Trusting the Finding here would
    make Budget an amplifier for an upstream mistake instead of a check on it.
    """
    total = Decimal(0)
    for day in days:
        for block in day.blocks:
            f = block.finding
            if f.kind not in PRICED_KINDS:
                continue
            listing = corpus.listing(f.city, f.name)
            if listing is None:
                # Invented. `checks.findings_exist_in_corpus` fails the plan for it; costing
                # it would be pricing a place that does not exist.
                _note(missing, f"{f.name} ({f.city}): not in the corpus — uncosted")
                continue
            ticket = listing.cost_for(traveler)
            if ticket is None:
                _note(missing, f"{f.name} ({f.city}): the listing quotes no price — uncosted")
                continue
            total += _inr(ticket)
    return total


# -- swaps: computed in code, chosen by the model ------------------------------


class _Candidate:
    """A saving that is real before anyone proposes it: the cheaper hotel band exists in that
    city's listings, the attraction is on the plan."""

    def __init__(self, drop: str, add: str, saves: Decimal, hint: str) -> None:
        self.drop, self.add, self.saves, self.hint = drop, add, saves, hint

    def as_swap(self, rationale: str) -> Swap:
        return Swap(drop=self.drop, add=self.add, saves_inr=self.saves, rationale=rationale)


class _Choice(BaseModel):
    id: int
    rationale: str


class _Choices(BaseModel):
    chosen: list[_Choice] = Field(default_factory=list)


def _swaps(
    overage: Decimal,
    constraints: TripConstraints,
    days: list[DayPlan],
    corpus: Corpus,
    llm: LLM | None,
    thrift: bool = False,
) -> list[Swap]:
    candidates = _candidates(constraints, days, corpus, thrift)
    if not candidates:
        # Nothing in the corpus is cheaper than what is planned. Honest: the plan stays
        # `over_budget=True` with no swaps, Review fails it, and the revision loop is told
        # the trip does not fit rather than being handed a fictional saving.
        log.warning("over budget by ₹%s with no cheaper option in the corpus", f"{overage:,.0f}")
        return []

    chosen = _model_chooses(candidates, overage, constraints, llm) if llm else []
    return _close_the_gap(chosen, candidates, overage)


def _candidates(
    constraints: TripConstraints, days: list[DayPlan], corpus: Corpus, thrift: bool = False
) -> list[_Candidate]:
    out: list[_Candidate] = []

    # A thrift plan has already *taken* the lodging and food savings — it is costed at the
    # cheaper band. Offering them again would be proposing a saving the traveller has
    # already made, and the arithmetic would double-count it into closing a gap it doesn't.
    for city, day_count in ([] if thrift else _days_per_city(days)):
        nights = _nights_in(city, days)
        median, budget = corpus.nightly_rate(city), corpus.nightly_rate(city, "budget")
        if nights and median and budget and budget < median:
            out.append(
                _Candidate(
                    drop=f"Mid-range hotels in {city} (₹{median:,.0f}/night)",
                    add=f"Budget guesthouses in {city} (₹{budget:,.0f}/night)",
                    saves=(_inr(median) - _inr(budget)) * nights,
                    hint=f"{nights} night(s) in {city}; the 25th percentile of its real listings",
                )
            )

        median_meal, cheap_meal = corpus.meal_cost(city), _cheap_meal(city, corpus)
        if day_count and median_meal and cheap_meal and cheap_meal < median_meal:
            out.append(
                _Candidate(
                    drop=f"Mid-range restaurants in {city} (₹{median_meal:,.0f}/meal)",
                    add=f"Street food and local eateries in {city} (₹{cheap_meal:,.0f}/meal)",
                    saves=(_inr(median_meal) - _inr(cheap_meal)) * MEALS_PER_DAY * day_count,
                    hint=f"{day_count} day(s) × {MEALS_PER_DAY} meals in {city}",
                )
            )

    for day in days:
        for block in day.blocks:
            f = block.finding
            if f.kind not in PRICED_KINDS or f.priority != "nice_to_have":
                continue  # a must_do is the reason they came; it is not a line item to trim
            listing = corpus.listing(f.city, f.name)
            ticket = listing.cost_for(constraints.traveler_type) if listing else None
            if not ticket:
                continue
            out.append(
                _Candidate(
                    drop=f"{f.name} ({f.city}), day {day.day}",
                    add="a free alternative that day — a market, a ghat, a walk",
                    saves=_inr(ticket),
                    hint=f"nice_to_have, {f.crowd_level} crowds: {f.why_it_fits}",
                )
            )

    out.sort(key=lambda c: c.saves, reverse=True)
    return out


def _cheap_meal(city: str, corpus: Corpus) -> float | None:
    """The 25th percentile of what the city's restaurants actually charge — the street-food
    end of a real distribution, not a number we picked."""
    prices = sorted(
        p
        for l in corpus.find(city, kind="eat", limit=500)
        if (p := l.price_inr) is not None and p > 0
    )
    return prices[max(0, len(prices) // 4 - 1)] if prices else None


def _model_chooses(
    candidates: list[_Candidate],
    overage: Decimal,
    constraints: TripConstraints,
    llm: LLM,
) -> list[Swap]:
    brief = [
        f"The plan costs ₹{overage:,.0f} more than the traveller's budget. Close that gap.",
        "",
        f"- Loves: {', '.join(constraints.preferences) or '—'}",
        f"- Wants to avoid: {', '.join(constraints.avoidances) or '—'}",
        "",
        "## Candidate savings (the figures are computed; choose by id)",
        "",
    ]
    brief += [
        f"{i}. **saves ₹{c.saves:,.0f}** — drop: {c.drop} · for: {c.add} ({c.hint})"
        for i, c in enumerate(candidates)
    ]
    brief += ["", "Choose the fewest ids whose savings cover the gap, and say why for each."]

    choices = llm.complete(
        system=PROMPT, user="\n".join(brief), schema=_Choices, tools=None
    )

    swaps: list[Swap] = []
    seen: set[int] = set()
    for choice in choices.chosen:
        if not 0 <= choice.id < len(candidates) or choice.id in seen:
            log.warning("budget: dropped an out-of-range or duplicate swap id %r", choice.id)
            continue
        seen.add(choice.id)
        swaps.append(candidates[choice.id].as_swap(choice.rationale))
    return swaps


def _close_the_gap(
    chosen: list[Swap], candidates: list[_Candidate], overage: Decimal
) -> list[Swap]:
    """A swap set that doesn't close the gap is not a proposal, it is a gesture.

    So the code finishes what the model started: the largest untaken savings are added, in
    order, until the overage is covered. If the corpus cannot cover it at all, the swaps say
    how far they get and `over_budget` stays true — an honest shortfall, not a fictional one.
    """
    swaps = list(chosen)
    taken = {s.drop for s in swaps}
    saved = sum((s.saves_inr for s in swaps), Decimal(0))

    for candidate in candidates:  # already sorted by saving, largest first
        if saved >= overage:
            break
        if candidate.drop in taken:
            continue
        swaps.append(
            candidate.as_swap(
                f"Needed to close the remaining ₹{overage - saved:,.0f}: {candidate.hint}."
            )
        )
        saved += candidate.saves

    if saved < overage:
        log.warning(
            "the corpus offers only ₹%s of the ₹%s needed — this trip does not fit its budget",
            f"{saved:,.0f}",
            f"{overage:,.0f}",
        )
    return swaps


# -- small helpers -------------------------------------------------------------


def _envelope_cities(constraints: TripConstraints, corpus: Corpus) -> list[str]:
    if constraints.cities:
        return list(constraints.cities)
    if not constraints.region:
        return []
    # Research is choosing the cities right now, in parallel, and will pick from the same
    # coverage-ranked shortlist. Size the envelope for that trip, not a different one.
    cities = corpus.cities_in(constraints.region)
    cities.sort(key=lambda c: sum(corpus.coverage(c).values()), reverse=True)
    count = max(1, min(_MAX_ENVELOPE_CITIES, (constraints.duration_days or 2) // 2))
    return cities[:count]


def _days_per_city(days: list[DayPlan]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for d in days:
        counts[d.city] = counts.get(d.city, 0) + 1
    return list(counts.items())


def _nights_in(city: str, days: list[DayPlan]) -> int:
    """Nights actually paid for in this city: a day whose *next* day leaves on an overnight
    train is a night on the train, not in a hotel."""
    nights = 0
    for today, tomorrow in zip(days, days[1:]):
        if today.city != city:
            continue
        hop = tomorrow.intercity_transit
        if not (hop and hop.overnight):
            nights += 1
    return nights


def _split(total: int, parts: int) -> list[int]:
    """Spread `total` over `parts` as evenly as it goes, remainder to the front."""
    base, extra = divmod(total, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def _typical_ticket(city: str, traveler: str, corpus: Corpus) -> Decimal:
    """The median admission in this city, at this traveller's rate — the pre-plan stand-in
    for tickets Research hasn't chosen yet. Free sights are part of the distribution and are
    left in: half of what there is to see in India costs nothing."""
    prices = [
        p
        for l in corpus.find(city, kind="see", limit=500)
        if (p := l.cost_for(traveler)) is not None
    ]
    return _inr(statistics.median(prices)) if prices else Decimal(0)


def _scaled_to(plan: BudgetPlan, budget: Decimal) -> BudgetPlan:
    """Scale the caps to fit, and keep `total` exactly the sum of its parts — the rounding
    remainder goes to `stay`, the largest line, where a rupee is invisible."""
    factor = budget / plan.total
    transport = _inr(plan.transport * factor)
    food = _inr(plan.food * factor)
    activities = _inr(plan.activities * factor)
    stay = budget - transport - food - activities
    return plan.model_copy(
        update={
            "stay": stay,
            "transport": transport,
            "food": food,
            "activities": activities,
            "total": stay + transport + food + activities,
        }
    )


def _sum(values) -> Decimal:
    return sum(values, Decimal(0))


def _inr(value) -> Decimal:
    return Decimal(str(value)).quantize(_RUPEE, rounding=ROUND_HALF_UP)


def _note(missing: list[str], line: str) -> None:
    if line not in missing:
        missing.append(line)
