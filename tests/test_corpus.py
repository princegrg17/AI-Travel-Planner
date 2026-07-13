"""Tests for the Wikivoyage India corpus and its query layer.

These are the guardrails on the data the whole planner is grounded in. Run:

    python -m pytest tests/test_corpus.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from planner.tools.corpus import Corpus, haversine_km, parse_price_inr


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return Corpus.load()


# -- price parsing ---------------------------------------------------------
# Wikivoyage `price=` is free text written by volunteers. This is where the
# Budget agent's numbers come from, so the parser is load-bearing.


@pytest.mark.parametrize(
    "text,expected",
    [
        ("₹200", 200.0),
        ("₹1,200 per night", 1200.0),
        ("Rs. 50-100", 75.0),          # range -> midpoint
        ("₹50–100 for snacks", 75.0),  # en-dash, not hyphen
        ("US$15", 1320.0),             # converted to INR
        ("free", 0.0),
        ("Free entry", 0.0),
        ("varies", None),              # no number -> no guess
        ("", None),
    ],
)
def test_parse_price_inr(text: str, expected: float | None) -> None:
    assert parse_price_inr(text) == expected


def test_free_with_a_price_is_not_free() -> None:
    # "Free for children, ₹200 for adults" must not collapse to 0.
    assert parse_price_inr("Free for children under 5, ₹200 adults") == 200.0


# -- dual pricing ----------------------------------------------------------
# Indian monuments charge foreigners 5-10x. Reading the resident rate for a foreign
# traveller understates the activities budget fivefold, and every downstream number
# stays self-consistent, so nothing else in the pipeline can catch it.


@pytest.mark.parametrize(
    "text,resident,foreigner",
    [
        ("₹50 for Indians, ₹300 for foreigners", 50.0, 300.0),
        # The foreigner rate comes FIRST here — neither side can just take text order.
        ("₹300 for foreigners and ₹25 for Indians", 25.0, 300.0),
        ("₹100/450 for Indians/foreigners", 100.0, 450.0),
        ("Indian nationals ₹40, foreigners ₹100", 40.0, 100.0),
        ("₹25 for Indians/SAARC and ₹250 for foreigners", 25.0, 250.0),
        ("₹100/20 for Indian adult/student and ₹500/100 for foreign adult/student",
         100.0, 500.0),
        ("₹200", 200.0, 200.0),   # single rate applies to both
        ("free", 0.0, 0.0),
    ],
)
def test_dual_rate_pricing(text: str, resident: float, foreigner: float) -> None:
    assert parse_price_inr(text) == resident
    assert parse_price_inr(text, traveler="foreigner") == foreigner


def test_amber_fort_foreigner_rate(corpus: Corpus) -> None:
    """The canonical trap: ₹100 for an Indian, ₹500 for a foreigner."""
    fort = next(
        l for l in corpus.find("Jaipur", kind="see", limit=200) if l.name == "Amber Fort"
    )
    assert fort.price_inr == 100.0
    assert fort.price_inr_foreigner == 500.0
    assert fort.cost_for("foreigner") == 500.0
    assert fort.cost_for("resident") == 100.0


def test_foreigners_never_pay_less(corpus: Corpus) -> None:
    for l in corpus.listings:
        res, foreign = l.price_inr, l.price_inr_foreigner
        if res is not None and foreign is not None:
            assert foreign >= res, f"{l.name}: foreigner {foreign} < resident {res}"


# -- corpus shape ----------------------------------------------------------


def test_corpus_covers_india_broadly(corpus: Corpus) -> None:
    assert len(corpus.places) > 1000
    assert len(corpus.listings) > 15000


def test_only_india(corpus: Corpus) -> None:
    """The crawl follows prose links abroad unless pruned by IsPartOf breadcrumb."""
    countries = [p.title for p in corpus.places.values() if p.kind == "country"]
    assert countries == ["India"]
    for foreign in ("Bangkok", "Bali", "Monaco", "Angkor Archaeological Park"):
        assert foreign not in corpus.places


@pytest.mark.parametrize(
    "city", ["Delhi", "Mumbai", "Jaipur", "Varanasi", "Agra", "Hampi", "Leh", "Kochi"]
)
def test_major_destinations_present(corpus: Corpus, city: str) -> None:
    assert corpus.resolve(city) is not None
    assert corpus.coverage(city), f"{city} has no listings"


def test_resolve_is_case_insensitive(corpus: Corpus) -> None:
    assert corpus.resolve("jaipur") == "Jaipur"
    assert corpus.resolve("Nowhere-at-all") is None


# -- hierarchy -------------------------------------------------------------


def test_cities_in_region(corpus: Corpus) -> None:
    """A user says 'Rajasthan'; the planner has to turn that into cities."""
    cities = corpus.cities_in("Rajasthan")
    assert {"Jaipur", "Jodhpur", "Udaipur", "Jaisalmer"} <= set(cities)


def test_cities_in_skips_stubs(corpus: Corpus) -> None:
    thin = corpus.cities_in("Kerala", min_listings=500)
    assert thin == []  # nothing is that rich; the filter is actually applied


# -- district rollup -------------------------------------------------------


def test_district_split_cities_roll_up(corpus: Corpus) -> None:
    """Delhi's POIs live on subpages like Delhi/Paharganj, not on Delhi itself.

    Without the rollup, searching for a restaurant in Delhi returns nothing.
    """
    coverage = corpus.coverage("Delhi")
    assert coverage.get("see", 0) > 100
    assert coverage.get("sleep", 0) > 20
    assert any(l.city.startswith("Delhi/") for l in corpus.find("Delhi", limit=500))


def test_consulates_are_not_sights(corpus: Corpus) -> None:
    """A bare {{listing}} is used for consulates; it must not rank as a top sight."""
    names = [l.name for l in corpus.find("Mumbai", kind="see", limit=10)]
    assert "United States" not in names
    assert "Gateway of India" in names


# -- search ----------------------------------------------------------------


def test_find_by_kind_and_keyword(corpus: Corpus) -> None:
    forts = corpus.find("Jaipur", kind="see", query="fort", limit=10)
    assert forts
    assert all(f.kind == "see" for f in forts)
    assert any("Fort" in f.name for f in forts)


def test_find_respects_price_ceiling(corpus: Corpus) -> None:
    cheap = corpus.find("Jaipur", kind="sleep", max_price_inr=1000, limit=50)
    assert all((p := l.price_inr) is None or p <= 1000 for l in cheap)


def test_findings_carry_attribution(corpus: Corpus) -> None:
    """Every POI must be traceable back to Wikivoyage (CC BY-SA requires it)."""
    for l in corpus.find("Jaipur", limit=20):
        assert l.source.startswith("https://en.wikivoyage.org/wiki/")


# -- budget ----------------------------------------------------------------


def test_nightly_rate_from_real_listings(corpus: Corpus) -> None:
    median = corpus.nightly_rate("Jaipur")
    budget = corpus.nightly_rate("Jaipur", "budget")
    assert median and budget
    assert budget <= median          # the 25th percentile is the cheaper end
    assert 100 < budget < 100_000    # sane rupee magnitude, not dollars


def test_missing_prices_return_none_rather_than_a_guess(corpus: Corpus) -> None:
    assert corpus.nightly_rate("Nowhere-at-all") is None
    assert corpus.meal_cost("Nowhere-at-all") is None


# -- intercity -------------------------------------------------------------


def test_intercity_distances_are_roughly_right(corpus: Corpus) -> None:
    # Delhi–Agra is ~230 km by road; allow the heuristic room but not fantasy.
    hop = corpus.intercity("Delhi", "Agra")
    assert 180 <= hop["distance_km"] <= 300
    assert hop["mode"] == "train (day) or road"


def test_intercity_picks_flight_for_long_hops(corpus: Corpus) -> None:
    hop = corpus.intercity("Delhi", "Kochi")  # ~2,600 km
    assert hop["distance_km"] > 2000
    assert hop["mode"] == "domestic flight"


def test_intercity_accepts_regions(corpus: Corpus) -> None:
    """Users say 'Goa' as readily as 'Jaipur', but Goa is a state with no POIs
    of its own — it must still resolve to a location."""
    hop = corpus.intercity("Mumbai", "Goa")
    assert hop is not None
    assert 300 < hop["distance_km"] < 800


def test_haversine() -> None:
    delhi, mumbai = (28.61, 77.21), (19.08, 72.88)
    assert 1100 < haversine_km(delhi, mumbai) < 1200  # ~1,150 km
