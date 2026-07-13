"""The pipeline, closed. Draft → review → revise → ship (architecture.md §2).

    A: Research ∥ Budget.envelope     (concurrent — neither needs the other)
    B: Logistics                      (needs Research)
    C: Budget.cost                    (needs the draft)
       synthesize → review → revise, up to MAX_REVISIONS

Three things here are load-bearing, and all three are about *not* doing work:

**Revisions are targeted.** `ReviewResult` says which check failed; `review.OWNER` says which
agent owns it. A budget miss re-runs Budget and the summary — not Research, not Logistics.
This is the difference between a loop that patches and a loop that rebuilds, and rebuilding
is how a revision costs more than the plan it is fixing (§9).

**A revision must actually change something.** Re-running the same agent with the same
inputs and a politely-worded complaint produces the same plan, twice, at twice the price. So
a budget failure doesn't just re-run Budget — it re-runs it in `thrift` mode, *taking* the
swaps it proposed last time. The feedback is what the model reads; the mode change is what
makes the number move.

**The loop is bounded, and running out is not a pass.** After MAX_REVISIONS the plan ships
with `caveats` naming every check it still fails, and the CLI exits non-zero. A planner that
quietly downgrades its standard when it can't meet it is worse than one that fails: it
produces a trip that looks reviewed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from planner.agents import budget as budget_agent
from planner.agents import logistics, research, review
from planner.agents.orchestrator import parse, synthesize
from planner.config import MAX_REVISIONS, MAX_RUN_COST_USD
from planner.llm.base import LLM, Usage
from planner.models import (
    BudgetPlan,
    Check,
    DayPlan,
    Finding,
    Itinerary,
    ReviewResult,
    TripConstraints,
)
from planner.tools.corpus import Corpus

log = logging.getLogger("planner.graph")


@dataclass
class Attempt:
    """One trip round the loop, kept so `--verbose` can show the cost of each (Phase 10).

    Revisions are where spend runs away, and a loop you cannot see the cost of is a loop you
    will not notice getting worse.
    """

    n: int
    reran: set[str]
    passed: bool
    failed: list[str]
    seconds: float
    cost_usd: float


@dataclass
class Run:
    """What a planning run produced, and what it cost to produce it."""

    itinerary: Itinerary
    review: ReviewResult
    attempts: list[Attempt] = field(default_factory=list)
    seconds: float = 0.0
    #: What the corpus cannot deliver of what the traveller asked for. Held separately from
    #: the review's failed checks because it is **not a failed check** — it is a true fact
    #: about the data, and the plan is as good as the data allows. Printing it under "this
    #: plan did not pass review" would tell the user the planner erred when it did not.
    gaps: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.review.passed

    @property
    def revisions(self) -> int:
        return max(len(self.attempts) - 1, 0)

    @property
    def cost_usd(self) -> float:
        return sum(a.cost_usd for a in self.attempts)


class PlanningFailed(RuntimeError):
    """The pipeline could not produce a plan at all — as opposed to producing one that
    fails its review, which ships with caveats. An honest failure, not a fictional trip."""


#: Called as each stage completes. A planning run takes minutes, and for a multi-agent system
#: the *coordination* is most of what there is to see (§10) — a UI with no view of it can only
#: show a spinner and hope. Optional, and failures in it never break a run: a broken progress
#: bar must not cost someone a plan.
Progress = Callable[[str, dict[str, Any]], None]


def _emit(progress: Progress | None, stage: str, **detail: Any) -> None:
    if progress is None:
        return
    try:
        progress(stage, detail)
    except Exception:  # noqa: BLE001 — a listener is a spectator, never a participant
        log.warning("progress listener raised on %r; continuing", stage, exc_info=True)


def plan(
    raw_request: str,
    *,
    author: LLM,
    worker: LLM,
    critic: LLM,
    corpus: Corpus,
    max_revisions: int = MAX_REVISIONS,
    max_cost_usd: float = MAX_RUN_COST_USD,
    allow_web: bool = True,
    progress: Progress | None = None,
) -> Run:
    """Free text → a checked itinerary. The only entry point the CLI and the web API need.

    `author` writes the summary (Sonnet), `worker` does research/logistics/budget (Sonnet), and
    `critic` reviews (Gemini — a different family, which is the entire point of §1).
    """
    started = time.perf_counter()
    meter = _Meter([author, worker, critic])

    _emit(progress, "parse.start")
    constraints = parse(raw_request, llm=author, corpus=corpus)
    _emit(
        progress,
        "parse.done",
        cities=constraints.cities,
        region=constraints.region,
        duration_days=constraints.duration_days,
        budget_inr=float(constraints.budget_inr) if constraints.budget_inr else None,
        traveler_type=constraints.traveler_type,
        preferences=constraints.preferences,
        avoidances=constraints.avoidances,
        unstated=constraints.unstated,
    )
    if missing := constraints.missing:
        # The parser records what the user never said. Planning around a guessed budget or a
        # guessed trip length is how a confident, complete, wrong itinerary gets built.
        raise PlanningFailed(
            f"The request doesn't say: {', '.join(missing)}. "
            "Ask the traveller rather than assuming — a guessed budget is invisible to "
            "every check downstream."
        )

    try:
        _emit(progress, "research.start", cities=constraints.cities or None)
        findings, envelope = _phase_a(constraints, worker, corpus, allow_web)
        log.info(
            "envelope: ₹%s of ₹%s allocated across stay/transport/food/activities",
            f"{envelope.total:,.0f}",
            f"{constraints.budget_inr:,.0f}",
        )
        _emit(
            progress,
            "research.done",
            findings=len(findings),
            cities=_cities_of(findings),
            envelope_inr=float(envelope.total),
        )

        _emit(progress, "logistics.start")
        days = logistics.plan_days(constraints, findings, llm=worker, corpus=corpus)
        _emit(
            progress,
            "logistics.done",
            days=len(days),
            hops=sum(1 for d in days if d.intercity_transit),
        )
    except (research.ResearchFailed, logistics.LogisticsFailed, budget_agent.BudgetFailed) as exc:
        # There is no draft yet, so there is nothing to ship with caveats. An agent that
        # refuses to build on thin material is doing its job; the honest answer is to say so,
        # not to hand the traveller a plausible-looking trip built on four listings.
        raise PlanningFailed(str(exc)) from exc

    # The first draft is always costed at the median band: the traveller set that budget
    # expecting to spend it, and starting them in a guesthouse to be safe is a worse trip
    # than they asked for. Thrift is what a *failed* review buys, not a precaution.
    # Computed once, in code, from the cities Research actually committed to. A stated
    # preference the corpus cannot serve is a fact about the data, not a judgment — and it is
    # the one failure the revision loop provably cannot fix (see the exhaustion rule below).
    gaps = research.coverage_gaps(constraints, _cities_of(findings), corpus)
    if gaps:
        log.warning("coverage gaps: %s", "; ".join(gaps))
        _emit(progress, "coverage.gaps", gaps=gaps)

    _emit(progress, "budget.start")
    costed = budget_agent.cost(constraints, days, corpus=corpus, llm=worker, thrift=False)
    _emit(
        progress,
        "budget.done",
        total_inr=float(costed.total),
        over_budget=costed.over_budget,
        swaps=len(costed.swaps),
    )

    _emit(progress, "synthesis.start")
    itinerary = synthesize(constraints, findings, days, costed, llm=author, gaps=gaps)
    _emit(progress, "synthesis.done")

    _emit(progress, "review.start")
    result = review.check(itinerary, raw_request, llm=critic, corpus=corpus)
    _emit(progress, "review.done", **_review_detail(result))

    run = Run(itinerary=itinerary, review=result, gaps=gaps)
    run.attempts.append(_attempt(0, set(), result, time.perf_counter() - started, meter))
    _emit(progress, "attempt.done", n=0, cost_usd=run.attempts[-1].cost_usd)

    run = _revise(
        run,
        raw_request,
        constraints,
        findings,
        days,
        gaps=gaps,
        author=author,
        worker=worker,
        critic=critic,
        corpus=corpus,
        max_revisions=max_revisions,
        max_cost_usd=max_cost_usd,
        allow_web=allow_web,
        meter=meter,
        progress=progress,
    )

    run.seconds = time.perf_counter() - started
    if not run.passed:
        # The honest-partial path. The plan ships, but it ships *saying* what is wrong with
        # it — and the CLI exits non-zero. Never a silent pass.
        run.itinerary = run.itinerary.with_caveats(run.review.failed_checks)
        log.warning(
            "shipping with %d unresolved check(s) after %d revision(s)",
            len(run.review.failed_checks),
            run.revisions,
        )

    log.info(
        "run: %s in %.1fs, %d revision(s), $%.4f",
        "passed" if run.passed else "SHIPPED WITH CAVEATS",
        run.seconds,
        run.revisions,
        run.cost_usd,
    )
    return run


# -- Phase A: the two things that don't need each other ------------------------


def _review_detail(result: ReviewResult) -> dict[str, Any]:
    """What a reviewer decided, flattened for a listener. The *evidence* travels with it —
    a check that says only "failed" tells a user nothing they can act on."""
    return {
        "passed": result.passed,
        "judgment_checks_ran": result.judgment_checks_ran,
        "checks": [
            {"name": c.name, "passed": c.passed, "evidence": c.evidence} for c in result.checks
        ],
    }


def _cities_of(findings: list[Finding]) -> list[str]:
    """The cities Research actually committed to — which for a region-only request is not
    known until it has chosen them."""
    seen: list[str] = []
    for f in findings:
        if f.city not in seen:
            seen.append(f.city)
    return seen


def _phase_a(
    constraints: TripConstraints, worker: LLM, corpus: Corpus, allow_web: bool
) -> tuple[list[Finding], BudgetPlan]:
    """Research and the envelope, concurrently.

    They are genuinely independent — the envelope is sized from the corpus's medians, not
    from what Research chooses — so running them in sequence would just add Research's
    latency to the wall clock for nothing. Research is the long pole (a dozen tool calls);
    the envelope is arithmetic and lands almost immediately.
    """
    with ThreadPoolExecutor(max_workers=2) as pool:
        findings = pool.submit(
            research.research, constraints, llm=worker, corpus=corpus, allow_web=allow_web
        )
        envelope = pool.submit(budget_agent.envelope, constraints, corpus=corpus)
        return findings.result(), envelope.result()


# -- the revision loop ---------------------------------------------------------


def _revise(
    run: Run,
    raw_request: str,
    constraints: TripConstraints,
    findings: list[Finding],
    days: list[DayPlan],
    *,
    gaps: list[str],
    author: LLM,
    worker: LLM,
    critic: LLM,
    corpus: Corpus,
    max_revisions: int,
    max_cost_usd: float,
    allow_web: bool,
    meter: _Meter,
    progress: Progress | None = None,
) -> Run:
    thrift = False
    #: Agents that have already had a revision spent on them. See the exhaustion rule below.
    spent_on: set[str] = set()

    for n in range(1, max_revisions + 1):
        if run.passed:
            return run

        if run.cost_usd >= max_cost_usd:
            # Checked *before* the revision, because that is the only moment at which
            # stopping still saves anything. A revision costs what the agents it re-runs
            # cost — mostly Research — so the decision to spend it has to be made in front
            # of it, not discovered after.
            log.warning(
                "stopping after %d revision(s): $%.2f spent, over the $%.2f ceiling",
                run.revisions,
                run.cost_usd,
                max_cost_usd,
            )
            run.review = _with_cost_caveat(run.review, run.cost_usd, max_cost_usd)
            return run

        started = time.perf_counter()
        deficient = review.deficient_agents(run.review)
        feedback = run.review.revision_instructions or ""

        # A revision must make progress. If an agent was already re-run to fix a check and
        # that check failed again, re-running it a *third* time is proven not to work — the
        # material to fix it does not exist. Live, this is exactly what happened: Gemini
        # failed `matches_stated_interests` because street food is genuinely thin in
        # Udaipur's and Jodhpur's corpus listings, so Research kept being re-run against
        # material that isn't there, at ~$0.23 a go, to arrive at the same plan.
        #
        # An honest caveat is the right answer to a coverage limit. Another revision is not.
        if exhausted := {a for a in deficient if a in spent_on}:
            log.warning(
                "not re-running %s again: it already had a revision and the same check "
                "failed — this is a limit of the corpus, not of the attempt",
                ", ".join(sorted(exhausted)),
            )
            deficient -= exhausted
            _emit(progress, "revision.exhausted", agents=sorted(exhausted))

        if not deficient:
            # Everything still failing is either unowned — a dead reviewer
            # (`judgment_checks_ran`), a request with no stated budget — or already had its
            # one revision and did not improve. No agent re-run fixes any of those, and
            # spending a full pipeline to prove it is the exact waste this loop exists to
            # avoid. The plan ships with the failed checks attached, which is the honest
            # answer: these are things we could not do, and we are saying so.
            log.info("revision %d skipped: nothing failing is any agent's to fix", n)
            return run

        log.info(
            "revision %d: re-running %s — to fix %s",
            n,
            ", ".join(sorted(deficient)),
            ", ".join(c.name for c in run.review.failed_checks),
        )
        _emit(
            progress,
            "revision.start",
            n=n,
            rerunning=sorted(deficient),
            to_fix=[c.name for c in run.review.failed_checks],
        )
        spent_on |= deficient

        try:
            if "research" in deficient:
                findings = research.research(
                    constraints, llm=worker, corpus=corpus, allow_web=allow_web,
                    feedback=feedback,
                )
            if deficient & {"research", "logistics"}:
                # Research re-running forces Logistics to as well: the days are built *from*
                # the findings, so keeping the old sequence would be sequencing places that
                # are no longer on the plan.
                days = logistics.plan_days(
                    constraints, findings, llm=worker, corpus=corpus, feedback=feedback
                )
            if "budget" in deficient:
                # The mode change, not the feedback, is what moves the number: re-costing at
                # the cheaper band *takes* the swaps that were proposed and ignored.
                thrift = True

            costed = budget_agent.cost(
                constraints, days, corpus=corpus, llm=worker, thrift=thrift
            )
            itinerary = synthesize(
                constraints, findings, days, costed, llm=author, feedback=feedback, gaps=gaps
            )
        except (research.ResearchFailed, logistics.LogisticsFailed, budget_agent.BudgetFailed) as exc:
            # An agent refusing to produce a worse plan is doing its job — but it must not
            # take the *existing* plan down with it. Live, Research's own crowd-demotion rule
            # left Jodhpur under its must_do minimum and raised, and a run holding a
            # complete, within-budget itinerary died with a traceback.
            #
            # So a failed revision keeps the plan it was trying to improve, and ships it with
            # the caveats it already had. The attempt is still recorded — a revision that
            # cost money and changed nothing is exactly what the cost log is for.
            log.warning("revision %d failed (%s: %s) — keeping the previous plan", n, type(exc).__name__, exc)
            run.attempts.append(
                _attempt(n, deficient, run.review, time.perf_counter() - started, meter)
            )
            return run

        _emit(progress, "review.start", n=n)
        result = review.check(itinerary, raw_request, llm=critic, corpus=corpus)
        _emit(progress, "review.done", **_review_detail(result))

        run.itinerary, run.review = itinerary, result
        run.attempts.append(
            _attempt(n, deficient, result, time.perf_counter() - started, meter)
        )
        _emit(progress, "attempt.done", n=n, cost_usd=run.attempts[-1].cost_usd)

    return run


def _with_cost_caveat(result: ReviewResult, spent: float, ceiling: float) -> ReviewResult:
    """Record that the loop stopped for money, not because the plan was good enough.

    This has to be visible. A run that quietly stopped revising looks exactly like a run
    that had nothing left to fix — and the plan ships either way, so the *only* thing
    distinguishing them is whether we said so.
    """
    return result.model_copy(
        update={
            "checks": [
                *result.checks,
                Check(
                    name="revision_budget",
                    passed=False,
                    evidence=(
                        f"stopped revising after ${spent:.2f}, at the ${ceiling:.2f} ceiling — "
                        "the checks below were never given another attempt"
                    ),
                ),
            ]
        },
        deep=True,
    )


class _Meter:
    """What each attempt cost, as opposed to what the adapters have spent in total.

    Adapters accumulate usage for the life of the instance, so an attempt's cost is the
    *difference* between two readings. The meter is created per run and holds its own
    baselines — a module-level cache keyed on the adapter would go stale the moment a second
    run reused an object, and would silently report revision 1 of run 2 as free.
    """

    def __init__(self, llms: list[LLM]) -> None:
        self.llms = llms
        self.seen = {id(llm): 0.0 for llm in llms}

    def since_last(self) -> float:
        total = 0.0
        for llm in self.llms:
            usage: Usage = llm.usage
            total += usage.cost_usd - self.seen[id(llm)]
            self.seen[id(llm)] = usage.cost_usd
        return round(total, 4)


def _attempt(
    n: int, reran: set[str], result: ReviewResult, seconds: float, meter: _Meter
) -> Attempt:
    return Attempt(
        n=n,
        reran=reran,
        passed=result.passed,
        failed=[c.name for c in result.failed_checks],
        seconds=seconds,
        cost_usd=meter.since_last(),
    )
