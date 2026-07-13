"""Query layer over the Wikivoyage India corpus.

This is the tool surface the Research, Logistics and Budget agents call. It replaces
the hand-written hotel/price fixtures the earlier design assumed: every POI here is
a real Wikivoyage listing, geocoded and attributed.

    corpus = Corpus.load()
    corpus.cities_in("Rajasthan")               -> ["Jaipur", "Jodhpur", ...]
    corpus.find("Jaipur", kind="see", limit=10) -> [Listing, ...]
    corpus.nightly_rate("Udaipur")              -> median ₹ from real {{sleep}} listings
"""

from __future__ import annotations

import json
import math
import re
import statistics
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "india"

WIKI_URL = "https://en.wikivoyage.org/wiki/{}"

# Wikivoyage prices are free text: "₹200", "Rs. 50-100", "₹1,200 per night",
# "US$15", "free". We want a number in INR, or None when there isn't one.
_USD_INR = 88.0  # static; trip planning doesn't need live FX
_MONEY_RE = re.compile(
    r"(?P<cur>₹|rs\.?|inr|us\$|\$|€|£)\s*(?P<lo>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*(?:-|–|to)\s*(?P<hi>\d[\d,]*(?:\.\d+)?))?",
    re.I,
)
_FREE_RE = re.compile(r"\b(free|no charge|gratis|no entry fee)\b", re.I)

_TO_INR = {"₹": 1.0, "rs": 1.0, "rs.": 1.0, "inr": 1.0,
           "us$": _USD_INR, "$": _USD_INR, "€": 96.0, "£": 112.0}

# Indian monuments charge foreigners 5-10x the resident rate: Amber Fort is ₹100 for
# an Indian and ₹500 for a foreigner; Badami is ₹25 vs ₹300. Take the first number in
# the string and a foreign traveller's activity budget is understated fivefold — and
# nothing downstream can catch it, because the arithmetic is all self-consistent.
# Word-bounded: matching "foreign" inside "foreigners" would skew the distance maths
# below, because the gap to a following number is measured from the end of the match.
_FOREIGN_RE = re.compile(r"\b(foreigners?|foreign|non-?indians?|overseas)\b", re.I)
_RESIDENT_RE = re.compile(r"\b(indians?|residents?|nationals?|locals?|saarc)\b", re.I)
# "₹100/450 for Indians/foreigners" — paired slash rates, resident first.
_SLASH_PAIR_RE = re.compile(
    r"(?:₹|rs\.?|inr)\s*(?P<res>\d[\d,]*)\s*/\s*(?P<for>\d[\d,]*)"
    r"[^.;]{0,30}?indians?\s*/\s*(?:foreign|non-?indian|overseas)",
    re.I,
)


def _money_value(m: re.Match) -> float:
    rate = _TO_INR.get(m.group("cur").lower(), 1.0)
    lo = float(m.group("lo").replace(",", ""))
    hi = float(m.group("hi").replace(",", "")) if m.group("hi") else lo
    return round((lo + hi) / 2 * rate, 2)


# A price splits into clauses, one per audience: "₹50 for Indians, ₹300 for foreigners".
# Matching a number to the *nearest* label fails here — ₹300 sits closer to "Indians"
# than ₹50 does, across the comma. So bind numbers to labels within a clause only.
_CLAUSE_RE = re.compile(r"[,;.]|\band\b|&", re.I)


def _clause_price(text: str, label: re.Pattern) -> float | None:
    """First money figure in the clause that mentions this audience."""
    for clause in _CLAUSE_RE.split(text):
        if label.search(clause) and (m := _MONEY_RE.search(clause)):
            return _money_value(m)
    return None


def parse_price_inr(text: str, *, traveler: str = "resident") -> float | None:
    """Best-effort ₹ figure from a Wikivoyage `price=` string. Midpoint of a range.

    Dual-rate listings are read according to `traveler`; a listing quoting one price
    returns it to both. See the note above `_FOREIGN_RE` for why this matters.
    """
    if not text:
        return None
    if _FREE_RE.search(text) and not _MONEY_RE.search(text):
        return 0.0

    dual = _FOREIGN_RE.search(text)
    if pair := _SLASH_PAIR_RE.search(text):
        side = "for" if traveler == "foreigner" else "res"
        return float(pair.group(side).replace(",", ""))

    if dual:
        # The first number in "₹300 for foreigners and ₹25 for Indians" is the
        # foreigner's, so neither side can just take text order — both must anchor
        # on their own label.
        wanted = _FOREIGN_RE if traveler == "foreigner" else _RESIDENT_RE
        if (value := _clause_price(text, wanted)) is not None:
            return value

    m = _MONEY_RE.search(text)
    return _money_value(m) if m else None


@dataclass(frozen=True)
class Listing:
    city: str
    kind: str
    name: str
    description: str = ""
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    price: str = ""
    hours: str = ""
    phone: str = ""
    url: str = ""

    @property
    def price_inr(self) -> float | None:
        """The resident (Indian) rate — what the listing quotes first."""
        return parse_price_inr(self.price)

    @property
    def price_inr_foreigner(self) -> float | None:
        """What a foreign tourist actually pays. 5-10x the resident rate at monuments.

        Clamped to at least the resident rate. Wikivoyage occasionally mis-tags a USD
        figure with a ₹ sign ("₹15,000-22,000, ₹400-525 for foreigners" — that second
        number is dollars), and under-costing is the direction that silently breaks a
        budget. When the source contradicts itself, charge the higher price.
        """
        foreign = parse_price_inr(self.price, traveler="foreigner")
        resident = parse_price_inr(self.price)
        if foreign is None or resident is None:
            return foreign if foreign is not None else resident
        return max(foreign, resident)

    def cost_for(self, traveler: str = "resident") -> float | None:
        return self.price_inr_foreigner if traveler == "foreigner" else self.price_inr

    @property
    def source(self) -> str:
        """Attribution back to the Wikivoyage page this POI came from (CC BY-SA)."""
        return WIKI_URL.format(self.city.replace(" ", "_"))


@dataclass(frozen=True)
class Place:
    title: str
    kind: str
    quality: str
    parent: str
    intro: str
    children: tuple[str, ...]
    get_in: str
    get_around: str
    url: str


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle km. Used to cluster a day's POIs and to sanity-check hops."""
    r = 6371.0
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(h)), 1)


class Corpus:
    """Loaded once at startup; read-only thereafter."""

    def __init__(self, places: list[Place], listings: list[Listing]) -> None:
        self.places = {p.title: p for p in places}
        self.listings = listings
        self._by_city: dict[str, list[Listing]] = {}
        for l in listings:
            self._by_city.setdefault(l.city, []).append(l)

        # Wikivoyage splits its biggest cities (Delhi, Mumbai, Kolkata...) into
        # district subpages, so the parent page holds almost no POIs — the food and
        # hotels live in "Delhi/Paharganj". Roll districts up into the parent, or a
        # search for restaurants in Delhi finds nothing.
        for place in places:
            districts = [
                c for c in place.children
                if (kid := self.places.get(c)) and kid.kind == "district"
            ]
            for district in districts:
                self._by_city.setdefault(place.title, []).extend(
                    self._by_city.get(district, [])
                )

    @classmethod
    def load(cls, data_dir: Path = DATA_DIR) -> "Corpus":
        raw_places = json.loads((data_dir / "places.json").read_text(encoding="utf-8"))
        raw_listings = json.loads((data_dir / "listings.json").read_text(encoding="utf-8"))
        places = [
            Place(
                title=p["title"], kind=p["kind"], quality=p.get("quality", ""),
                parent=p.get("parent", ""), intro=p.get("intro", ""),
                children=tuple(p.get("children", [])),
                get_in=p.get("get_in", ""), get_around=p.get("get_around", ""),
                url=p["url"],
            )
            for p in raw_places
        ]
        listings = [Listing(**l) for l in raw_listings]
        return cls(places, listings)

    # -- hierarchy ---------------------------------------------------------

    @cached_property
    def regions(self) -> list[str]:
        return sorted(p.title for p in self.places.values() if p.kind == "region")

    def cities_in(self, region: str, *, min_listings: int = 5) -> list[str]:
        """Every city under a region/state, at any depth, that has enough content.

        `min_listings` filters out stub pages — a city with two POIs can't fill a day
        and would send the Research agent hunting for things that aren't there.
        """
        out, stack, seen = [], [region], {region}
        while stack:
            place = self.places.get(stack.pop())
            if not place:
                continue
            for child in place.children:
                if child in seen:
                    continue
                seen.add(child)
                stack.append(child)
                kid = self.places.get(child)
                if kid and kid.kind in ("city", "park"):
                    if len(self._by_city.get(child, [])) >= min_listings:
                        out.append(child)
        return sorted(out)

    def place(self, title: str) -> Place | None:
        return self.places.get(title)

    def listing(self, city: str, name: str) -> Listing | None:
        """The exact listing an agent claims it used, or None if it doesn't exist.

        This is the anti-hallucination gate (checks.py): a Finding that doesn't
        round-trip through here was invented, not selected. Matching is
        case/whitespace-insensitive but otherwise exact — a fuzzy match here would
        quietly bless "Amber Palace Fort" as if it were Amber Fort, which is the
        precise failure this is meant to catch.
        """
        wanted = " ".join(name.split()).casefold()
        for l in self._by_city.get(self.resolve(city) or city, []):
            if " ".join(l.name.split()).casefold() == wanted:
                return l
        return None

    def resolve(self, name: str) -> str | None:
        """Case-insensitive title lookup, so 'jaipur' and 'JAIPUR' both work."""
        if name in self.places:
            return name
        lowered = name.strip().lower()
        for title in self.places:
            if title.lower() == lowered:
                return title
        return None

    # -- POI search --------------------------------------------------------

    def find(
        self,
        city: str,
        *,
        kind: str | None = None,
        query: str = "",
        max_price_inr: float | None = None,
        geocoded_only: bool = False,
        limit: int = 20,
    ) -> list[Listing]:
        """POIs in a city, optionally filtered by kind, keyword, and price ceiling.

        Ranked by keyword hits, then by having coordinates and a description — a
        listing the Logistics agent can't place on a map is worth less to us.
        """
        items = self._by_city.get(self.resolve(city) or city, [])
        terms = [t for t in re.split(r"\W+", query.lower()) if len(t) > 2]

        def score(l: Listing) -> tuple:
            haystack = f"{l.name} {l.description}".lower()
            hits = sum(haystack.count(t) for t in terms)
            return (hits, l.lat is not None, len(l.description) > 80)

        out = []
        for l in items:
            if kind and l.kind != kind:
                continue
            if geocoded_only and l.lat is None:
                continue
            if max_price_inr is not None:
                p = l.price_inr
                if p is not None and p > max_price_inr:
                    continue
            if terms and score(l)[0] == 0:
                continue
            out.append(l)

        out.sort(key=score, reverse=True)
        return out[:limit]

    # -- budget ------------------------------------------------------------

    def nightly_rate(self, city: str, percentile: str = "median") -> float | None:
        """Typical ₹/night from the city's real {{sleep}} listings.

        This is what the Budget agent costs `stay` against, instead of a made-up
        per-city band. Returns None for cities whose listings carry no prices.
        """
        prices = [
            p for l in self.find(city, kind="sleep", limit=500)
            if (p := l.price_inr) is not None and p > 0
        ]
        if not prices:
            return None
        prices.sort()
        if percentile == "budget":  # 25th percentile — the backpacker end
            return round(prices[max(0, len(prices) // 4 - 1)], 2)
        return round(statistics.median(prices), 2)

    def meal_cost(self, city: str) -> float | None:
        """Typical ₹ per meal from the city's real {{eat}} listings."""
        prices = [
            p for l in self.find(city, kind="eat", limit=500)
            if (p := l.price_inr) is not None and p > 0
        ]
        return round(statistics.median(prices), 2) if prices else None

    # -- intercity logistics -----------------------------------------------

    def city_center(self, city: str) -> tuple[float, float] | None:
        """Median coordinate of a city's geocoded POIs.

        Wikivoyage doesn't publish a city centroid, but a few hundred POIs imply one.
        Median, not mean, so an outlying airport or hill fort doesn't drag it.
        """
        title = self.resolve(city) or city
        pts = [
            (l.lat, l.lon)
            for l in self._by_city.get(title, [])
            if l.lat is not None and l.lon is not None
        ]
        # Users say "Goa" and "Kerala" as freely as they say "Jaipur", but a region
        # page carries no POIs of its own. Fall back to the spread of its cities.
        place = self.places.get(title)
        if not pts and place and place.kind == "region":
            pts = [
                (l.lat, l.lon)
                for child in self.cities_in(title)
                for l in self._by_city.get(child, [])
                if l.lat is not None and l.lon is not None
            ]
        if not pts:
            return None
        return (
            round(statistics.median(p[0] for p in pts), 5),
            round(statistics.median(p[1] for p in pts), 5),
        )

    def intercity(self, origin: str, dest: str) -> dict | None:
        """Distance and a sane travel mode for a hop between two Indian cities.

        Heuristic, not a booking API (see architecture.md §6): straight-line km scaled
        by 1.3 for real road/rail routing, then the mode Indians would actually take
        at that distance. Hours and cost are broad bands — the Budget agent needs an
        order of magnitude, not a fare quote.
        """
        a, b = self.city_center(origin), self.city_center(dest)
        if not a or not b:
            return None
        km = round(haversine_km(a, b) * 1.3)  # crow-flies -> routed distance

        if km < 30:
            mode, kmph, cost_per_km = "taxi / auto-rickshaw", 25, 25.0
        elif km < 300:
            mode, kmph, cost_per_km = "train (day) or road", 45, 2.0
        elif km < 800:
            mode, kmph, cost_per_km = "overnight train", 50, 1.5
        else:
            mode, kmph, cost_per_km = "domestic flight", 550, 6.0

        hours = round(km / kmph, 1)
        if mode == "domestic flight":
            hours = round(hours + 3.5, 1)  # transfers, security, the 90-minute buffer
        return {
            "origin": origin,
            "dest": dest,
            "distance_km": km,
            "mode": mode,
            "hours": hours,
            "est_cost_inr": round(max(km * cost_per_km, 150), -1),
            "overnight": mode == "overnight train",
        }

    def coverage(self, city: str) -> dict[str, int]:
        """How much do we actually know about this city? Guards against planning a
        day in a place the corpus barely covers."""
        counts: dict[str, int] = {}
        for l in self._by_city.get(self.resolve(city) or city, []):
            counts[l.kind] = counts.get(l.kind, 0) + 1
        return counts
