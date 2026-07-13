"""Phase 9 — the pipeline closes: draft → review → revise → ship.

Every agent is stubbed here, and that is the point. What Phase 9 adds is not planning, it is
**control flow** — who re-runs when a check fails, how many times, and what ships when the
loop runs out. Those are properties of the graph, and a test that called real agents would be
testing Research's taste instead, slowly and at a dollar a go.

So the agents are counters. The assertions are about *what got re-run*, because "a budget
failure must not re-run Research" is only a real guarantee if it's asserted on call counts
rather than believed on the strength of an if-statement.
"""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from planner import graph
from planner.agents import budget as budget_agent
from planner.agents import logistics, research, review
from planner.models import (
    Block,
    BudgetPlan,
    Check,
    DayPlan,
    Finding,
    Itinerary,
    ReviewResult,
    TripConstraints,
)
from planner.tools.corpus import Corpus

CANONICAL = (
    "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. "
    "Love forts and street food, hate crowds."
)


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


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


def finding(corpus, name="Amber Fort", city="Jaipur") -> Finding:
    listing = corpus.listing(city, name)
    assert listing is not None
    return Finding(
        city=city,
        name=listing.name,
        kind="sight",
        priority="must_do",
        crowd_level="low",
        est_cost_inr=Decimal(str(round(listing.price_inr or 0))),
        lat=listing.lat,
        lon=listing.lon,
        why_it_fits="forts, as asked",
        source=listing.source,
    )


def days_for(corpus) -> list[DayPlan]:
    f = finding(corpus)
    return [
        DayPlan(
            day=n,
            city="Jaipur",
            lodging_area="Old City",
            blocks=[Block(time_of_day="morning", finding=f, travel_minutes=10)],
        )
        for n in (1, 2)
    ]


def a_budget(total="20000") -> BudgetPlan:
    return BudgetPlan(
        stay=Decimal(total), transport=0, food=0, activities=0, total=Decimal(total)
    )


class Spy:
    """A stub agent that counts how many times the graph decided it was to blame."""

    def __init__(self, returns):
        self.returns = returns
        self.calls = 0
        self.kwargs: list[dict] = []

    def __call__(self, *args, **kw):
        self.calls += 1
        self.kwargs.append(kw)
        value = self.returns
        return value(**kw) if callable(value) else value

    @property
    def feedback(self) -> list[str | None]:
        return [kw.get("feedback") for kw in self.kwargs]


class StubLLM:
    """The graph never inspects a model's output — it inspects the agents'. This exists only
    so `plan()` has something to hand to `parse()` and to the cost meter."""

    model = "stub"

    def __init__(self):
        from planner.llm.base import Usage

        self.usage = Usage(model="stub")

    def complete(self, *, schema, **_):
        raise AssertionError("no LLM should be called: every agent is stubbed")


def wire(monkeypatch, corpus, *, reviews: list[ReviewResult], costed=None):
    """Stub out every agent, and hand Review a scripted sequence of verdicts."""
    spies = {
        "parse": Spy(constraints()),
        "research": Spy([finding(corpus)]),
        "envelope": Spy(a_budget()),
        "logistics": Spy(days_for(corpus)),
        "cost": Spy(costed or (lambda **kw: a_budget())),
        "synthesize": Spy(
            lambda **kw: Itinerary(
                constraints=constraints(),
                days=days_for(corpus),
                budget=a_budget(),
                summary="a plan",
            )
        ),
    }
    verdicts = iter(reviews)
    spies["review"] = Spy(lambda **kw: next(verdicts))

    monkeypatch.setattr(graph, "parse", spies["parse"])
    monkeypatch.setattr(research, "research", spies["research"])
    monkeypatch.setattr(budget_agent, "envelope", spies["envelope"])
    monkeypatch.setattr(logistics, "plan_days", spies["logistics"])
    monkeypatch.setattr(budget_agent, "cost", spies["cost"])
    monkeypatch.setattr(graph, "synthesize", spies["synthesize"])
    monkeypatch.setattr(review, "check", spies["review"])
    return spies


def run(**kw) -> graph.Run:
    llm = StubLLM()
    return graph.plan(CANONICAL, author=llm, worker=llm, critic=llm, **kw)


def passing() -> ReviewResult:
    return ReviewResult(
        passed=True, checks=[Check(name="day_count", passed=True, evidence="2 of 2")]
    )


def failing(*names: str) -> ReviewResult:
    return ReviewResult(
        passed=False,
        checks=[Check(name=n, passed=False, evidence=f"{n} is wrong") for n in names],
        revision_instructions="fix it",
    )


# --- the happy path ------------------------------------------------------------


def test_a_passing_first_draft_ships_with_no_revisions(monkeypatch, corpus):
    spies = wire(monkeypatch, corpus, reviews=[passing()])

    result = run(corpus=corpus)

    assert result.passed
    assert result.revisions == 0
    assert result.itinerary.caveats == []
    assert spies["research"].calls == 1
    assert spies["review"].calls == 1


# --- targeted re-runs: the whole reason the loop is affordable -----------------


def test_a_budget_failure_does_not_re_run_research(monkeypatch, corpus):
    """The exit criterion, asserted on call counts rather than vibes. A loop that rebuilds
    everything on every failure is a loop whose revision costs more than the plan."""
    spies = wire(monkeypatch, corpus, reviews=[failing("budget_within_limit"), passing()])

    result = run(corpus=corpus)

    assert result.passed
    assert result.revisions == 1
    assert spies["research"].calls == 1  # not re-run
    assert spies["logistics"].calls == 1  # not re-run
    assert spies["cost"].calls == 2  # re-costed
    assert spies["synthesize"].calls == 2  # the summary always follows the numbers


def test_a_budget_revision_actually_takes_the_swaps_it_proposed(monkeypatch, corpus):
    """Re-running Budget with the same inputs and a politely-worded complaint produces the
    same number, twice, at twice the price. `thrift=True` is what makes it move."""
    spies = wire(monkeypatch, corpus, reviews=[failing("budget_within_limit"), passing()])

    run(corpus=corpus)

    first, second = (kw["thrift"] for kw in spies["cost"].kwargs)
    assert first is False  # the draft is costed at the median band...
    assert second is True  # ...the revision takes the cheaper one it offered


def test_a_research_failure_re_runs_logistics_too(monkeypatch, corpus):
    """The days are built *from* the findings. Keeping the old sequence would be sequencing
    places that are no longer on the plan."""
    spies = wire(monkeypatch, corpus, reviews=[failing("matches_stated_interests"), passing()])

    run(corpus=corpus)

    assert spies["research"].calls == 2
    assert spies["logistics"].calls == 2


def test_a_pacing_failure_re_runs_logistics_but_not_research(monkeypatch, corpus):
    spies = wire(monkeypatch, corpus, reviews=[failing("realistic_pacing"), passing()])

    run(corpus=corpus)

    assert spies["research"].calls == 1
    assert spies["logistics"].calls == 2


def test_the_re_run_agent_is_told_why(monkeypatch, corpus):
    """A revision with no feedback is just the same request again."""
    spies = wire(monkeypatch, corpus, reviews=[failing("realistic_pacing"), passing()])

    run(corpus=corpus)

    assert spies["logistics"].feedback[-1] == "fix it"


# --- the bound, and what happens when it runs out ------------------------------


def test_an_unfixable_plan_ships_with_caveats_and_does_not_pass(monkeypatch, corpus):
    """Never a silent pass. The plan ships *saying* what is wrong with it, and the CLI exits
    non-zero on exactly this.

    It also stops after **one** revision, not two: Budget was re-run to fix
    `budget_within_limit`, the check failed again, and re-running the same agent a third time
    with the same inputs is proven not to work. A revision must make progress or it is just
    a bill."""
    spies = wire(monkeypatch, corpus, reviews=[failing("budget_within_limit")] * 3)

    result = run(corpus=corpus)

    assert not result.passed
    assert result.revisions == 1  # one attempt to fix it, then honesty
    assert spies["cost"].calls == 2  # Budget was not re-run a third time
    assert any("budget_within_limit" in c for c in result.itinerary.caveats)


def test_an_agent_that_failed_to_fix_its_check_does_not_get_a_second_revision(
    monkeypatch, corpus
):
    """Found live, and it is what made the canonical run cost $2.25: Gemini kept failing
    `matches_stated_interests` because street food is genuinely thin in Udaipur's and
    Jodhpur's corpus listings. Research was re-run against material that does not exist,
    at ~$0.23 a go, to arrive at the same plan.

    A coverage limit is not a planning error. The honest answer is a caveat, not a bill."""
    spies = wire(monkeypatch, corpus, reviews=[failing("matches_stated_interests")] * 3)

    result = run(corpus=corpus)

    assert not result.passed
    assert spies["research"].calls == 2  # one revision, not two
    assert result.revisions == 1


def test_the_loop_stops_at_the_cost_ceiling_and_says_so(monkeypatch, corpus):
    """The revision loop is the runaway risk, and it already ran away: a canonical run with
    two revisions cost $2.25. The ceiling turns that from something you find on the invoice
    into something the run tells you — and a run cut short for money must *say* it was, or
    it looks exactly like a run that had nothing left to fix."""
    spies = wire(monkeypatch, corpus, reviews=[failing("budget_within_limit")] * 3)

    llm = StubLLM()
    llm.usage.model = "claude-sonnet-5"
    llm.usage.input_tokens = 10_000_000  # $30 of spend, well past any sane ceiling

    result = graph.plan(CANONICAL, author=llm, worker=llm, critic=llm, corpus=corpus)

    assert not result.passed
    assert result.revisions == 0  # the first revision was never started
    assert spies["cost"].calls == 1
    assert any("revision_budget" in c for c in result.itinerary.caveats)
    assert any("ceiling" in c for c in result.itinerary.caveats)


def test_a_normal_run_is_not_stopped_by_the_ceiling(monkeypatch, corpus):
    spies = wire(monkeypatch, corpus, reviews=[failing("budget_within_limit"), passing()])

    result = run(corpus=corpus)  # the stub LLM spends nothing

    assert result.passed
    assert result.revisions == 1
    assert spies["cost"].calls == 2


def test_a_dead_reviewer_is_not_revised_against(monkeypatch, corpus):
    """`judgment_checks_ran` belongs to no agent — no re-run fixes a dead Gemini. Spending a
    full pipeline to prove that is the exact waste the loop exists to avoid."""
    dead = ReviewResult(
        passed=False,
        checks=[Check(name="judgment_checks_ran", passed=False, evidence="Gemini timed out")],
        revision_instructions="the reviewer was unreachable",
        judgment_checks_ran=False,
    )
    spies = wire(monkeypatch, corpus, reviews=[dead])

    result = run(corpus=corpus)

    assert not result.passed
    assert result.revisions == 0  # nothing was re-run...
    assert spies["cost"].calls == 1
    assert result.itinerary.caveats  # ...but the user is told


def test_a_failed_revision_keeps_the_plan_it_was_trying_to_improve(monkeypatch, corpus):
    """Found live. Research's own crowd-demotion rule left Jodhpur under its `must_do`
    minimum and raised `ResearchFailed` on revision 2 — and a run holding a complete,
    within-budget itinerary died with a traceback.

    An agent refusing to produce a worse plan is doing its job. It must not take the existing
    plan down with it."""
    spies = wire(monkeypatch, corpus, reviews=[failing("matches_stated_interests")])

    def refuse(**kw):
        raise research.ResearchFailed("too little grounded material to plan: Jodhpur")

    spies["research"].returns = lambda **kw: (
        [finding(corpus)] if spies["research"].calls == 1 else refuse()
    )

    result = run(corpus=corpus)

    assert not result.passed
    assert result.itinerary.summary == "a plan"  # the good draft survived
    assert result.itinerary.caveats  # and ships saying what is wrong with it
    assert len(result.attempts) == 2  # the failed revision is still costed and recorded


def test_a_request_missing_a_budget_is_asked_about_not_guessed(monkeypatch, corpus):
    """Planning around a guessed budget is how a confident, complete, wrong itinerary gets
    built — and no downstream check can see it."""
    wire(monkeypatch, corpus, reviews=[passing()])
    monkeypatch.setattr(graph, "parse", Spy(constraints(budget_inr=None)))

    with pytest.raises(graph.PlanningFailed, match="budget"):
        run(corpus=corpus)


# --- concurrency ---------------------------------------------------------------


def test_research_and_the_envelope_run_concurrently(monkeypatch, corpus):
    """Phase A: they are genuinely independent — the envelope is sized from the corpus's
    medians, not from what Research chooses — so running them in sequence would add
    Research's latency to the wall clock for nothing."""
    spies = wire(monkeypatch, corpus, reviews=[passing()])

    def slow(value, seconds=0.3):
        def run_slowly(**kw):
            time.sleep(seconds)
            return value
        return run_slowly

    spies["research"].returns = slow([finding(corpus)])
    spies["envelope"].returns = slow(a_budget())

    started = time.perf_counter()
    run(corpus=corpus)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.55  # 0.6s if serial; both sleeps overlap
