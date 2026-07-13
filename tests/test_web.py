"""The web surface. Offline: no keys, no network, no planning.

What is worth testing here is *not* that FastAPI works. It is the two things that could
quietly betray the project through a pretty front end:

1. **A replay must be a record, not a re-render.** A saved run has to round-trip back into a
   real `Itinerary` and `ReviewResult` — same days, same failed checks, same cost. If a
   replay can drift from what the pipeline actually produced, the demo is a lie.
2. **The checks must travel with the plan.** The product is a *checked, grounded* itinerary.
   An API that serves the days and drops the review has served the easy half and thrown away
   the half that makes it trustworthy.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from planner.graph import Attempt, Run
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
from planner.web import api, store


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


@pytest.fixture
def runs_dir(tmp_path, monkeypatch):
    """A store of its own. A test that wrote into `data/runs/` would poison the gallery."""
    monkeypatch.setattr(store, "RUNS_DIR", tmp_path)
    return tmp_path


def a_run(corpus, *, passed: bool = False) -> Run:
    listing = corpus.listing("Jaipur", "Amber Fort")
    finding = Finding(
        city="Jaipur",
        name=listing.name,
        kind="sight",
        priority="must_do",
        crowd_level="high",
        est_cost_inr=Decimal(str(round(listing.price_inr or 0))),
        lat=listing.lat,
        lon=listing.lon,
        why_it_fits="forts, as asked",
        source=listing.source,
    )
    itinerary = Itinerary(
        constraints=TripConstraints(
            region="Rajasthan",
            cities=["Jaipur"],
            duration_days=1,
            budget_inr=Decimal("60000"),
            preferences=["forts", "street food"],
        ),
        days=[
            DayPlan(
                day=1,
                city="Jaipur",
                lodging_area="Amer",
                blocks=[Block(time_of_day="morning", finding=finding, travel_minutes=12)],
            )
        ],
        budget=BudgetPlan(
            stay=Decimal("1899"),
            transport=Decimal("300"),
            food=Decimal("600"),
            activities=Decimal("100"),
            total=Decimal("2899"),
        ),
        summary="A day in Jaipur.",
        caveats=["street food: the corpus knows of almost nothing matching this in Jodhpur (0)"],
    )
    checks = [Check(name="day_count", passed=True, evidence="1 of 1")]
    if not passed:
        checks.append(
            Check(name="realistic_pacing", passed=False, evidence="day 1 is a commute")
        )
    review = ReviewResult(
        passed=passed,
        checks=checks,
        revision_instructions=None if passed else "[logistics] fix the pacing",
    )
    run = Run(itinerary=itinerary, review=review, gaps=list(itinerary.caveats), seconds=530.0)
    run.attempts.append(
        Attempt(n=0, reran=set(), passed=passed, failed=[], seconds=273.0, cost_usd=0.41)
    )
    return run


# --- the store: a replay is a record ------------------------------------------


def test_a_saved_run_round_trips_into_the_real_contracts(corpus, runs_dir):
    """If a saved run cannot become an `Itinerary` and a `ReviewResult` again, it was never
    a record of anything — and a replay built on it is a re-enactment, not evidence."""
    run_id = store.save(a_run(corpus), "7 days in Rajasthan")

    itinerary, review = store.as_run(store.load(run_id))

    assert itinerary.days[0].blocks[0].finding.name == "Amber Fort"
    assert itinerary.budget.total == Decimal("2899")
    assert [c.name for c in review.failed_checks] == ["realistic_pacing"]


def test_the_index_lists_newest_first_without_the_whole_itinerary(corpus, runs_dir):
    store.save(a_run(corpus), "first trip")
    store.save(a_run(corpus, passed=True), "second trip")

    listed = store.index()

    assert len(listed) == 2
    assert listed[0]["created_at"] >= listed[1]["created_at"]
    assert "itinerary" not in listed[0]  # the gallery does not need to ship every day
    assert listed[0]["cities"] == ["Jaipur"]


def test_a_run_id_cannot_escape_the_runs_directory(runs_dir):
    """`run_id` arrives from a URL. A store that will read `../../.env` if asked nicely is
    a hole, not a store."""
    assert store.load("../../../.env") is None
    assert store.load("..%2f..%2f.env") is None


# --- the API ------------------------------------------------------------------


@pytest.fixture
def client(corpus, runs_dir) -> TestClient:
    api.CORPUS = corpus  # loaded once; never reload the corpus per test
    return TestClient(api.app)


def test_health_reports_the_corpus_and_whether_a_live_run_is_even_possible(client):
    """The UI disables 'plan live' up front rather than letting someone wait nine minutes
    for a missing-key failure."""
    body = client.get("/api/health").json()

    assert body["places"] > 1000
    assert body["listings"] > 19000
    assert body["models"]["critic"].startswith("gemini")  # the critic is another family
    assert isinstance(body["live_available"], bool)


def test_a_replayed_run_carries_its_checks_and_says_it_is_a_replay(client, corpus):
    """The product is a *checked* itinerary. An API that serves the days and drops the review
    has served the easy half — and a replay that doesn't admit it is one is a demo that
    pretends to be doing work."""
    run_id = store.save(a_run(corpus), "7 days in Rajasthan")

    body = client.get(f"/api/runs/{run_id}").json()

    assert body["replay"] is True
    assert body["passed"] is False
    assert any(not c["passed"] for c in body["review"]["checks"])
    assert body["gaps"]  # what the corpus could not deliver travels with the plan
    assert body["itinerary"]["days"][0]["blocks"][0]["finding"]["source"].startswith(
        "https://en.wikivoyage.org/"
    )  # every recommendation still traces to its listing


def test_an_unknown_run_is_a_404_not_a_500(client):
    assert client.get("/api/runs/20260101-000000-nope").status_code == 404
