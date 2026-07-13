"""Phase 4 — the broken-fixture suite. **This is the project's tripwire.**

A Review agent that passes everything is worse than no Review agent: it manufactures
confidence. These fixtures are the only thing standing between us and that, so they get
run on every prompt edit, and a *newly passing* bad fixture is a P0 regression, not a
pleasant surprise.

The seven broken plans split into two groups, and the split is the point:

- Five are caught **mechanically** — day count, missing city, budget, the invented fort,
  the foreigner costed at resident rates. These run offline, deterministically, free.
- Two (`crowded`, `wrong_theme`) are **mechanically flawless**. Every number adds up,
  every place is real and correctly priced. They can only be caught by judgment, and if
  a mechanical check ever starts catching them, the fixture has stopped testing what it
  was written to test — so that's asserted explicitly below.

The judgment tests are `live`: Gemini allows **20 requests/day** total, and a run of the
planner spends up to 3. A suite that burned the day's quota is a suite nobody would run
twice, so it spends 3 calls and only on the fixtures that genuinely require a model.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from planner.agents import review
from planner.checks import run_mechanical
from planner.config import REVIEW_MODEL
from planner.llm import GeminiLLM, LLMError
from planner.llm.quota import Quota, QuotaExhausted
from planner.models import Itinerary
from planner.tools.corpus import Corpus

FIXTURES = Path(__file__).parent / "fixtures" / "itineraries"

CANONICAL = (
    "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. "
    "Love forts and street food, hate crowds."
)
REQUESTS = {
    "crowded": "2 days in Agra. ₹20,000. I want to see the Mughal monuments but I really hate crowds.",
    "wrong_theme": "3 days in Jaipur, ₹60,000. Love forts and street food, hate crowds.",
}


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


def load(name: str) -> Itinerary:
    return Itinerary.model_validate_json((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def request_for(name: str) -> str:
    return REQUESTS.get(name, CANONICAL)


def failures(itinerary: Itinerary, corpus: Corpus) -> dict[str, str]:
    return {c.name: c.evidence for c in run_mechanical(itinerary, corpus) if not c.passed}


# --- every fixture is a *valid* Itinerary. A broken plan, not broken JSON. ---


@pytest.mark.parametrize(
    "name",
    ["good", "too_many_days", "missing_jodhpur", "over_budget", "resident_price",
     "invented_fort", "crowded", "wrong_theme"],
)
def test_fixture_parses(name):
    """If a fixture failed to *parse*, it would be rejected for the wrong reason and
    the check it was written to exercise would never run."""
    assert load(name).days


# --- the five mechanical catches --------------------------------------------


def test_good_passes_every_mechanical_check(corpus):
    assert failures(load("good"), corpus) == {}


def test_too_many_days_is_rejected(corpus):
    caught = failures(load("too_many_days"), corpus)
    assert "day_count" in caught
    assert "8 day(s)" in caught["day_count"] and "asked for 7" in caught["day_count"]


def test_missing_jodhpur_is_rejected(corpus):
    caught = failures(load("missing_jodhpur"), corpus)
    assert "Jodhpur" in caught["cities_covered"]


def test_over_budget_is_rejected(corpus):
    caught = failures(load("over_budget"), corpus)
    assert "budget_within_limit" in caught
    assert "80,000" in caught["budget_within_limit"] and "60,000" in caught["budget_within_limit"]


def test_invented_fort_is_caught_by_the_corpus_check(corpus):
    """The anti-hallucination gate. A plausible-sounding fort that does not exist —
    nothing but the corpus can tell the difference."""
    caught = failures(load("invented_fort"), corpus)
    assert "findings_exist_in_corpus" in caught
    assert "Chandrapal Fort" in caught["findings_exist_in_corpus"]
    # And it is the ONLY thing wrong with the plan — every other number is fine, which
    # is exactly why no other check could have saved us.
    assert set(caught) == {"findings_exist_in_corpus"}


def test_resident_price_is_caught_by_the_pricing_check(corpus):
    """The India-specific trap, and the reason Phase 1 exists.

    A foreign traveller costed at Amber Fort's ₹100 resident rate instead of ₹500. The
    itinerary is internally consistent at every step: the blocks add up to the
    activities line, the activities line adds up to the total, the total is under
    budget. Read it and it is flawless. Only the corpus knows it is wrong.
    """
    caught = failures(load("resident_price"), corpus)
    assert "attractions_priced_for_traveler" in caught

    evidence = caught["attractions_priced_for_traveler"]
    assert "Amber Fort" in evidence
    assert "₹500" in evidence and "₹100" in evidence  # what they pay vs what was charged

    # The same plan, for a resident, is correct. The bug is the *traveller*, not the plan.
    assert "attractions_priced_for_traveler" not in failures(load("good"), corpus)


# --- the two that mechanical checks must NOT catch ---------------------------


@pytest.mark.parametrize("name", ["crowded", "wrong_theme"])
def test_the_judgment_fixtures_are_mechanically_flawless(name, corpus):
    """If this ever fails, the fixture has stopped testing judgment.

    `crowded` (the Taj at midday on a Saturday, for someone who hates crowds) and
    `wrong_theme` (bars and a cinema, for someone who asked for forts and street food)
    are both arithmetically perfect and fully corpus-grounded. A mechanical check that
    starts catching them is a mechanical check that got lucky — and the LLM half of
    Review would then be untested while appearing to work.
    """
    assert failures(load(name), corpus) == {}


# --- fail-closed -------------------------------------------------------------


class DeadLLM:
    """Gemini, unreachable."""

    def __init__(self, exc: Exception):
        self.exc = exc

    def complete(self, **_):
        raise self.exc


def test_a_dead_reviewer_never_yields_an_unqualified_pass(corpus):
    """Network kill mid-run. The good plan is mechanically perfect — the tempting bug is
    to ship it as reviewed. It must ship as *partially* reviewed, loudly."""
    result = review.check(
        load("good"), CANONICAL, llm=DeadLLM(LLMError("connection reset")), corpus=corpus
    )

    assert result.passed is False
    assert result.judgment_checks_ran is False
    caveat = next(c for c in result.checks if c.name == "judgment_checks_ran")
    assert "NOT reviewed" in caveat.evidence
    # The mechanical verdicts survive the outage — they are not collateral damage.
    assert all(c.passed for c in result.checks if c.name != "judgment_checks_ran")


def test_exhausted_daily_quota_degrades_the_claim_not_the_standard(corpus):
    """20 requests/day is a hard ceiling; tomorrow is not an option mid-run. Running out
    must read like a dead reviewer, not like a pass."""
    result = review.check(
        load("good"),
        CANONICAL,
        llm=DeadLLM(QuotaExhausted("Gemini daily limit reached (20 requests/day).")),
        corpus=corpus,
    )

    assert result.passed is False and result.judgment_checks_ran is False
    assert "20 requests/day" in result.revision_instructions or any(
        "20 requests/day" in c.evidence for c in result.checks
    )


def test_a_reviewer_that_skips_a_check_is_treated_as_having_failed_it(corpus):
    """Not returning a check is not the same as passing it. The fail-open reading of a
    missing check is how a critic quietly stops criticising."""

    class LazyLLM:
        def complete(self, *, schema, **_):
            return schema.model_validate(
                {"checks": [{"name": "realistic_pacing", "passed": True, "evidence": "fine"}]}
            )

    result = review.check(load("good"), CANONICAL, llm=LazyLLM(), corpus=corpus)

    assert result.passed is False
    skipped = {c.name for c in result.checks if not c.passed}
    assert "matches_stated_interests" in skipped and "respects_avoidances" in skipped


def test_mechanical_failures_name_the_agent_that_must_fix_them(corpus):
    """The revision loop patches; it does not rebuild. That needs an addressee."""
    result = review.check(
        load("over_budget"), CANONICAL, llm=DeadLLM(LLMError("down")), corpus=corpus
    )
    assert "[budget]" in result.revision_instructions

    result = review.check(
        load("invented_fort"), CANONICAL, llm=DeadLLM(LLMError("down")), corpus=corpus
    )
    assert "[research]" in result.revision_instructions


# --- the quota itself --------------------------------------------------------


def test_quota_blocks_on_rpm_rather_than_burning_a_429(tmp_path):
    slept: list[float] = []
    clock = [0.0]
    q = Quota(rpm=5, tpm=250_000, rpd=20, state_path=tmp_path / "q.json",
              sleep=lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)),
              now=lambda: clock[0])

    for _ in range(5):
        q.acquire(100)
    assert slept == []

    q.acquire(100)  # the 6th within the minute must wait, not fail
    assert slept and slept[0] > 55


def test_quota_raises_on_the_daily_cap_and_remembers_it_across_processes(tmp_path):
    state = tmp_path / "q.json"
    clock = [0.0]

    def fresh():  # a new process, same key, same day
        return Quota(rpm=5, tpm=250_000, rpd=20, state_path=state,
                     sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])

    for i in range(20):
        fresh().acquire(100)
    assert fresh().remaining_today == 0

    with pytest.raises(QuotaExhausted, match="20 requests/day"):
        fresh().acquire(100)


# --- live: the judgment half -------------------------------------------------

live = pytest.mark.skipif(not os.environ.get("GOOGLE_API_KEY"), reason="needs GOOGLE_API_KEY")


@pytest.fixture(scope="module")
def gemini() -> GeminiLLM:
    return GeminiLLM(REVIEW_MODEL)


@live
@pytest.mark.live
def test_live_good_plan_passes_review(corpus, gemini):
    result = review.check(load("good"), CANONICAL, llm=gemini, corpus=corpus)
    assert result.judgment_checks_ran
    assert result.passed, [
        (c.name, c.evidence) for c in result.checks if not c.passed
    ]
    assert all(c.evidence.strip() for c in result.checks)  # no check passes silently


@live
@pytest.mark.live
@pytest.mark.parametrize("name", ["crowded", "wrong_theme"])
def test_live_the_llm_catches_what_the_code_cannot(name, corpus, gemini):
    """The Taj at noon on a Saturday, and a nightlife plan for a fort lover. Both are
    mechanically perfect (asserted above); only judgment rejects them."""
    result = review.check(load(name), request_for(name), llm=gemini, corpus=corpus)

    assert result.passed is False
    failed = {c.name for c in result.checks if not c.passed}
    assert failed <= set(review.JUDGMENT_CHECKS), f"a mechanical check fired: {failed}"

    expected = "respects_avoidances" if name == "crowded" else "matches_stated_interests"
    assert expected in failed, [(c.name, c.evidence) for c in result.checks]
    assert result.revision_instructions
