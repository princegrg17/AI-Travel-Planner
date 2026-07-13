"""The typed contracts between agents (architecture.md §3).

Agents are swappable as long as they honour these. Three rules run through the
whole file:

1. **Money is ₹.** A foreign-currency budget converts once, at parse time, and
   `TripConstraints.currency_note` records what the user actually said.
2. **Arithmetic is checked in Python, never trusted from the LLM.** `BudgetPlan`
   refuses to exist if its total disagrees with its parts.
3. **`ReviewResult` stays flat.** It is the one contract that crosses the provider
   boundary to Gemini, whose schema dialect is narrower than Anthropic's — flat
   primitives, enums, and lists of flat objects only. Complexity belongs in
   `Itinerary`, which is Claude-only and where it is free.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TravelerType = Literal["resident", "foreigner"]
FindingKind = Literal["neighborhood", "sight", "food", "experience", "lodging"]
Priority = Literal["must_do", "nice_to_have"]
CrowdLevel = Literal["low", "medium", "high"]
TimeOfDay = Literal["morning", "afternoon", "evening"]

# Anything above this in a single day means the plan is fiction, not an itinerary
# (architecture.md §4, Logistics). Enforced in checks.py, stated here so both the
# prompt and the check read the same number.
MAX_INTRACITY_TRANSIT_MIN = 90

_MONEY_EPSILON = Decimal("1")  # ₹1 — rounding slack, not a licence to be wrong


class TripConstraints(BaseModel):
    """What the user asked for. The only thing downstream agents see of the request
    — which is exactly why Review is given the *raw* string instead (§4)."""

    region: str | None = None
    #: `None` when the user never said. "Plan a trip to India" has no duration, and a
    #: required field here would *force* the parser to invent one — a field that cannot
    #: be empty is a field that will be filled with a guess. What's missing is recorded
    #: in `unstated` and asked for; it is never assumed.
    duration_days: int | None = Field(default=None, ge=1, le=60)
    #: May be empty: the user named a region ("Kerala") and Research must choose.
    cities: list[str] = Field(default_factory=list)
    #: `None` when unstated — same reasoning as `duration_days`.
    budget_inr: Decimal | None = Field(default=None, gt=0)
    #: Set iff the user gave a non-₹ budget: "user said $700; converted at ₹88/USD".
    currency_note: str | None = None
    #: Drives which price the Budget agent reads. Indian monuments charge foreigners
    #: 5–10× (Amber Fort: ₹100 vs ₹500), and nothing downstream catches a miss —
    #: every number stays self-consistent at the wrong rate.
    traveler_type: TravelerType = "resident"
    preferences: list[str] = Field(default_factory=list)
    avoidances: list[str] = Field(default_factory=list)
    #: Things the user never said. Assumptions live here rather than in the fields
    #: above, where they'd be indistinguishable from what was actually asked.
    unstated: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _needs_a_destination(self) -> "TripConstraints":
        if not self.cities and not self.region:
            raise ValueError("a trip needs either `cities` or a `region`; got neither")
        return self

    @property
    def missing(self) -> list[str]:
        """What the user must supply before a plan can be built. The CLI asks; the
        planner does not fill these in for them."""
        return [
            name
            for name, value in (("duration_days", self.duration_days), ("budget_inr", self.budget_inr))
            if value is None
        ]


class Finding(BaseModel):
    """One place worth going, selected from the corpus — never recalled from
    training data. `source` is the anti-hallucination gate and is required."""

    city: str
    name: str
    kind: FindingKind
    priority: Priority
    crowd_level: CrowdLevel
    est_cost_inr: Decimal = Field(ge=0)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    #: Must cite a preference from TripConstraints — grounding, not decoration.
    why_it_fits: str
    #: The Wikivoyage page URL. Required, not optional (CC BY-SA attribution too).
    source: str = Field(min_length=1)


class Block(BaseModel):
    """A slot in a day: one Finding, plus what it costs to get there."""

    time_of_day: TimeOfDay
    finding: Finding
    travel_minutes: int = Field(ge=0)
    note: str | None = None


class Transit(BaseModel):
    """An intercity hop. `overnight` is load-bearing: an overnight train saves both a
    hotel night and a travel day, so it does *not* consume the day it happens on."""

    origin: str
    dest: str
    mode: Literal["train", "overnight_train", "bus", "flight", "taxi"]
    duration_minutes: int = Field(ge=0)
    cost_inr: Decimal = Field(ge=0)
    overnight: bool = False
    note: str | None = None

    @model_validator(mode="after")
    def _overnight_train_is_overnight(self) -> "Transit":
        if self.mode == "overnight_train" and not self.overnight:
            raise ValueError("mode='overnight_train' must set overnight=True")
        return self


class DayPlan(BaseModel):
    day: int = Field(ge=1)  # 1-indexed; uniqueness is enforced by Itinerary
    city: str
    lodging_area: str
    blocks: list[Block] = Field(default_factory=list)
    intercity_transit: Transit | None = None

    @property
    def transit_minutes(self) -> int:
        """Intra-city only. The intercity hop is a separate budget (see checks.py)."""
        return sum(b.travel_minutes for b in self.blocks)


class Swap(BaseModel):
    """A Budget *proposal*. Budget never mutates the itinerary — single writer (§4)."""

    drop: str
    add: str
    saves_inr: Decimal = Field(gt=0)
    rationale: str


class BudgetPlan(BaseModel):
    stay: Decimal = Field(ge=0)
    transport: Decimal = Field(ge=0)
    food: Decimal = Field(ge=0)
    activities: Decimal = Field(ge=0)
    total: Decimal = Field(ge=0)
    over_budget: bool = False
    swaps: list[Swap] = Field(default_factory=list)
    #: Cities whose corpus listings carry no prices. Reported, never guessed —
    #: an invented number silently corrupts every total above it.
    missing_prices: list[str] = Field(default_factory=list)
    #: What this total does *not* cover. A foreigner handed a ₹60,000 plan will assume it
    #: includes the flight to India unless told otherwise, and the omission is invisible:
    #: every number below it is correct.
    excludes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _total_is_the_sum_of_its_parts(self) -> "BudgetPlan":
        parts = self.stay + self.transport + self.food + self.activities
        if abs(self.total - parts) > _MONEY_EPSILON:
            raise ValueError(
                f"BudgetPlan.total ({self.total}) != stay+transport+food+activities "
                f"({parts}). LLM arithmetic is not trusted; fix the parts."
            )
        return self


class Check(BaseModel):
    """One review assertion. `evidence` must point at the day or line item that
    satisfies it — a check that passes without evidence is a check that didn't run."""

    name: str
    passed: bool
    evidence: str


class ReviewResult(BaseModel):
    """Crosses the provider boundary to Gemini. **Keep it flat** (see module docstring).

    `judgment_checks_ran=False` is the fail-closed path: Gemini errored or returned
    garbage, we fell back to mechanical checks only, and the user is told so. It is
    never an unqualified pass.
    """

    passed: bool
    checks: list[Check] = Field(default_factory=list)
    revision_instructions: str | None = None
    judgment_checks_ran: bool = True

    @property
    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]

    @model_validator(mode="after")
    def _failures_demand_instructions(self) -> "ReviewResult":
        if self.passed and any(not c.passed for c in self.checks):
            raise ValueError("ReviewResult.passed=True with a failing check")
        return self


class Itinerary(BaseModel):
    """The artifact the user receives. Claude-only, so it can afford nesting."""

    constraints: TripConstraints
    days: list[DayPlan]
    budget: BudgetPlan
    summary: str
    #: Populated only on the honest-partial path: the plan shipped, but these checks
    #: never passed. Non-empty means the CLI exits non-zero.
    caveats: list[str] = Field(default_factory=list)

    @field_validator("days")
    @classmethod
    def _days_are_unique_and_contiguous(cls, days: list[DayPlan]) -> list[DayPlan]:
        numbers = [d.day for d in days]
        if len(set(numbers)) != len(numbers):
            raise ValueError(f"duplicate day numbers: {sorted(numbers)}")
        if numbers and sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise ValueError(f"days must be 1..{len(numbers)}, got {sorted(numbers)}")
        return days

    @property
    def findings(self) -> list[Finding]:
        return [b.finding for d in self.days for b in d.blocks]

    def with_caveats(self, failed_checks: list[Check]) -> "Itinerary":
        """The honest-partial path: after MAX_REVISIONS, ship the plan *with* what's
        still wrong with it, rather than pretending it passed. Returns a copy — the
        Itinerary itself is never mutated in place."""
        return self.model_copy(
            update={
                "caveats": [
                    *self.caveats,
                    *(f"{c.name}: {c.evidence}" for c in failed_checks),
                ]
            },
            deep=True,
        )
