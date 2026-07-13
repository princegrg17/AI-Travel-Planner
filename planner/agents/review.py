"""The Review agent. The keystone — everything downstream is graded by what happens here.

Two halves, and the split is the whole design:

- **Mechanical** (`checks.py`, pure Python): day counts, arithmetic, corpus existence,
  traveller pricing. Decidable, so decided in code. These always run.
- **Judgment** (Gemini): does this match "forts and street food"? does it genuinely
  avoid crowds? is the pacing survivable? Not decidable, so given to a model — and to a
  model from a *different family than the author*, because a Claude critic of a Claude
  plan shares the blind spot that produced it (architecture.md §1).

**Fail-closed is the invariant.** Gemini erroring, timing out, returning garbage, or
running out of its 20-per-day quota must never produce an unqualified pass. It produces
the mechanical checks plus an explicit, visible caveat that the judgment checks did not
run. A critic that goes quiet when it breaks is worse than no critic: it manufactures
confidence. So the failure path degrades the *claim*, never the standard.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import BaseModel, Field

from planner.checks import run_mechanical
from planner.llm.base import LLM, LLMError
from planner.llm.quota import QuotaExhausted
from planner.models import Check, Itinerary, ReviewResult
from planner.tools.corpus import Corpus

log = logging.getLogger("planner.agents.review")

PROMPT = (Path(__file__).resolve().parents[2] / "prompts" / "review.gemini.md").read_text(
    encoding="utf-8"
)

#: The judgment checks Gemini is asked for, by name. Pinned here so a prompt edit that
#: quietly drops one shows up as a missing check rather than as a smaller, easier review.
JUDGMENT_CHECKS = (
    "matches_stated_interests",
    "respects_avoidances",
    "realistic_pacing",
    "internally_coherent",
)


class _Judgment(BaseModel):
    """Gemini's half. Flat by necessity — see models.py on the narrower schema dialect."""

    checks: list[Check] = Field(default_factory=list)
    revision_instructions: str | None = None


def check(itinerary: Itinerary, raw_request: str, *, llm: LLM, corpus: Corpus) -> ReviewResult:
    """Review a plan against the user's own words. Never raises — a broken critic is
    reported as a caveat, not thrown at the caller mid-run."""
    checks = run_mechanical(itinerary, corpus)
    judgment_ran = True
    instructions: list[str] = []

    try:
        judgment = _ask_gemini(itinerary, raw_request, llm)
        checks += judgment.checks
        if judgment.revision_instructions:
            instructions.append(judgment.revision_instructions)
    except (LLMError, QuotaExhausted) as exc:
        # The fail-closed path. Note what does NOT happen: we do not pass, and we do not
        # retry into the next day's quota.
        log.warning("judgment checks did not run: %s", exc)
        judgment_ran = False
        checks.append(
            Check(
                name="judgment_checks_ran",
                passed=False,
                evidence=(
                    f"The Gemini reviewer was unreachable ({type(exc).__name__}: {exc}). "
                    "Interest match, crowd avoidance, and pacing were NOT reviewed. "
                    "The mechanical checks below still hold."
                ),
            )
        )

    failed = [c for c in checks if not c.passed]
    if failed and not instructions:
        # A mechanical failure with no LLM to write the instructions still has to say
        # what to fix — otherwise the revision loop has nothing to act on.
        instructions.append(_instructions_for(failed))

    return ReviewResult(
        passed=not failed,
        checks=checks,
        revision_instructions="\n".join(instructions) or None,
        judgment_checks_ran=judgment_ran,
    )


def _ask_gemini(itinerary: Itinerary, raw_request: str, llm: LLM) -> _Judgment:
    user = (
        "## The traveller's request, verbatim\n\n"
        f"{raw_request}\n\n"
        "## The proposed itinerary\n\n"
        "```json\n"
        f"{itinerary.model_dump_json(indent=2)}\n"
        "```\n\n"
        f"Return exactly these checks: {', '.join(JUDGMENT_CHECKS)}."
    )
    judgment = llm.complete(system=PROMPT, user=user, schema=_Judgment, tools=None)

    returned = {c.name for c in judgment.checks}
    missing = [n for n in JUDGMENT_CHECKS if n not in returned]
    if missing:
        # A check that wasn't returned wasn't performed. Recording it as a failure is
        # the fail-closed reading; assuming it passed is the fail-open one.
        judgment.checks += [
            Check(name=n, passed=False, evidence="the reviewer did not return this check")
            for n in missing
        ]
    return judgment


#: Which agent to re-run for which failed check. The revision loop uses this to patch
#: rather than rebuild — a budget miss should not re-run Research (§9), and a loop that
#: re-runs everything on every failure is a loop whose cost doubles for nothing.
OWNER = {
    # mechanical
    "day_count": "logistics",
    "cities_covered": "logistics",
    "budget_within_limit": "budget",
    "intracity_transit_cap": "logistics",
    "intercity_hop_count": "logistics",
    "findings_exist_in_corpus": "research",
    "attractions_priced_for_traveler": "budget",
    # judgment (Gemini). What the traveller came for is Research's to choose; how the days
    # are paced is Logistics'; whether the plan hangs together as a story is synthesis's.
    "matches_stated_interests": "research",
    "respects_avoidances": "research",
    "realistic_pacing": "logistics",
    "internally_coherent": "synthesis",
}


def deficient_agents(result: ReviewResult) -> set[str]:
    """The agents a revision should actually re-run.

    `judgment_checks_ran` has no owner on purpose: no re-run fixes a dead reviewer, and
    re-running the whole pipeline because Gemini timed out would burn a full pipeline's
    spend to arrive at exactly the same plan.
    """
    return {
        owner
        for check in result.failed_checks
        if (owner := OWNER.get(check.name)) is not None
    }


def _instructions_for(failed: list[Check]) -> str:
    # An unowned failure (`judgment_checks_ran`) is not addressed to an agent — no
    # re-run fixes a dead reviewer — but it still has to be *said*, or a plan that
    # failed review would carry no explanation of why.
    return "\n".join(
        f"[{OWNER.get(c.name, 'unassigned')}] {c.name}: {c.evidence}" for c in failed
    )
