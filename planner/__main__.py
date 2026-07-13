"""`python -m planner "<request>"` — the pipeline, end to end.

Deliberately plain: Phase 10 owns the day-by-day table, the budget breakdown and `--verbose`.
What this has to get right *now* is the contract at the edges — **a plan that failed its
review exits non-zero, and says why.** A planner that prints a beautiful itinerary and exits
0 whether or not it passed is a planner nobody can trust or script against.
"""

from __future__ import annotations

import logging
import sys

from planner.config import ORCHESTRATOR_MODEL, REVIEW_MODEL, WORKER_MODEL, Settings
from planner.graph import PlanningFailed, plan
from planner.llm import ClaudeLLM, GeminiLLM
from planner.tools.corpus import Corpus


def main(argv: list[str]) -> int:
    if not argv:
        print('usage: python -m planner "Plan a 7-day trip to Rajasthan…"', file=sys.stderr)
        return 2

    verbose = "--verbose" in argv
    request = " ".join(a for a in argv if not a.startswith("--"))

    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(name)s: %(message)s",
    )
    Settings.load()  # both keys, before any work is done

    try:
        run = plan(
            request,
            author=ClaudeLLM(model=ORCHESTRATOR_MODEL),
            worker=ClaudeLLM(model=WORKER_MODEL),
            critic=GeminiLLM(model=REVIEW_MODEL),
            corpus=Corpus.load(),
        )
    except PlanningFailed as exc:
        print(f"\nCannot plan this trip: {exc}\n", file=sys.stderr)
        return 1

    it = run.itinerary
    print(f"\n{it.summary}\n")

    for day in it.days:
        if hop := day.intercity_transit:
            print(f"  ~ {hop.origin} → {hop.dest} by {hop.mode.replace('_', ' ')} ~")
        print(f"Day {day.day} — {day.city} (staying in {day.lodging_area})")
        for block in day.blocks:
            print(f"    {block.time_of_day:<10} {block.finding.name}")

    b = it.budget
    print(
        f"\nStay ₹{b.stay:,.0f} · Transport ₹{b.transport:,.0f} · Food ₹{b.food:,.0f} · "
        f"Activities ₹{b.activities:,.0f}\nTotal ₹{b.total:,.0f}"
    )
    for line in b.excludes:
        print(f"  excludes {line}")

    if run.gaps:
        # NOT a failed check. The corpus cannot serve something they asked for, the plan is
        # as good as the data allows, and saying "this plan did not pass review" here would
        # blame the planner for a limit of Wikivoyage.
        print("\nWhat this trip cannot give you (a limit of the data, not of the plan):")
        for gap in run.gaps:
            print(f"  ! {gap}")

    if failed := run.review.failed_checks:
        # The honest-partial path, and the reason for the non-zero exit below.
        print("\nThis plan did NOT pass review:")
        for check in failed:
            print(f"  ✗ {check.name}: {check.evidence}")

    if verbose:
        print(
            f"\n{run.revisions} revision(s), {run.seconds:.0f}s, ${run.cost_usd:.2f}"
        )
        for a in run.attempts:
            reran = ", ".join(sorted(a.reran)) or "initial draft"
            print(
                f"  attempt {a.n} ({reran}): "
                f"{'passed' if a.passed else 'failed ' + ', '.join(a.failed)} "
                f"— {a.seconds:.0f}s, ${a.cost_usd:.2f}"
            )

    return 0 if run.passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
