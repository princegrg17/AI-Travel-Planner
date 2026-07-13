"""Distance, clustering, and how long a hop across an Indian city actually takes.

All of this is arithmetic over the coordinates Phase 1 crawled, and all of it is
deliberately *not* asked of a model. Amber, Jaigarh and Nahargarh belong on one day
because they sit within a few km of each other on the same ridge — that is a fact in the
data, not a judgment, and a model asked to eyeball it will sometimes say otherwise.

The number that matters most here is the speed. Indian intra-city transit is not European:
Delhi is 1,484 km² and 8 km of it can be 45 minutes. Cost a day at a naive 30 km/h and
every plan comes out optimistic, the 90-minute cap stops binding, and the itinerary quietly
becomes a document about traffic.
"""

from __future__ import annotations

from planner.models import Finding
from planner.tools.corpus import haversine_km

#: Effective door-to-door km/h, including the waiting and the last 200 m on foot. These are
#: surface speeds; the Delhi Metro is faster, which is why Delhi is not lower still.
CITY_KMPH: dict[str, float] = {
    "Delhi": 15.0,
    "Mumbai": 14.0,
    "Kolkata": 15.0,
    "Bangalore": 14.0,
    "Chennai": 18.0,
    "Hyderabad": 18.0,
    "Pune": 18.0,
    "Ahmedabad": 20.0,
    "Jaipur": 20.0,
}

#: Everywhere else. A tier-2 Indian city is slow but not Mumbai-slow.
DEFAULT_KMPH = 22.0

#: No trip across a city is instant: the auto has to be found, the traffic light is red.
MIN_HOP_MINUTES = 5

#: Hotel → first stop of the day. Lodging is chosen near the day's cluster, so this is a
#: short hop by construction; it is counted rather than ignored because a day of three
#: sights is really four journeys.
LODGING_HOP_KM = 3.0

#: When a listing has no coordinates (roughly half the corpus), assume a typical
#: cross-town-ish hop rather than pretending the leg is free. Optimism here is what makes
#: the transit cap stop biting.
UNGEOCODED_HOP_KM = 6.0

#: Nobody travels in a straight line. Qutub Minar to the Red Fort is 15.6 km as the crow
#: flies and about 22 km as the auto-rickshaw drives, around the Ring Road — so a
#: crow-flies distance understates every leg of every day by ~40%. `corpus.intercity()`
#: applies the same correction (at 1.3) to intercity hops; a dense city street grid is
#: worse than a highway, not better.
ROUTE_FACTOR = 1.4

#: Single-linkage threshold: two sights chain into one cluster if they are within this of
#: each other. Calibrated on the Jaipur hill forts, which are the case this has to get
#: right: Amber→Jaigarh is 0.8 km but Jaigarh→Nahargarh is 8.3, and all three are one day's
#: ridge circuit that any Jaipur guide sells as a single trip. At 8 km Nahargarh splits off
#: into a cluster of one — technically defensible, obviously wrong to a traveller.
#: This is a *proposal* of what could share a day, not a promise that it fits; the
#: 90-minute cap in checks.py is what actually protects the day, and it still binds.
CLUSTER_RADIUS_KM = 10.0

#: The hard assertion Phase 7 exists to be able to make: no two sights on the same day may
#: be further apart than this. Bigger than the clustering radius, because single-linkage
#: chains (A–B–C, each 8 km apart) can legitimately stretch further than one link.
MAX_SAME_DAY_SPREAD_KM = 20.0


def city_kmph(city: str) -> float:
    return CITY_KMPH.get(city, DEFAULT_KMPH)


def travel_minutes(city: str, km: float) -> int:
    """Realistic door-to-door minutes for a hop of `km` inside `city`."""
    return max(MIN_HOP_MINUTES, round(km / city_kmph(city) * 60))


def distance_between(a: Finding, b: Finding) -> float:
    """Km actually travelled between two findings — routed, not crow-flies.

    `UNGEOCODED_HOP_KM` when either lacks coordinates: already a routed estimate, so it is
    not scaled again.
    """
    if a.lat is None or a.lon is None or b.lat is None or b.lon is None:
        return UNGEOCODED_HOP_KM
    return round(haversine_km((a.lat, a.lon), (b.lat, b.lon)) * ROUTE_FACTOR, 1)


def leg_minutes(city: str, ordered: list[Finding]) -> list[int]:
    """Minutes for each leg of a day, in order: hotel → first stop, then stop to stop."""
    minutes = [travel_minutes(city, LODGING_HOP_KM)] if ordered else []
    for prev, nxt in zip(ordered, ordered[1:]):
        minutes.append(travel_minutes(city, distance_between(prev, nxt)))
    return minutes


def spread_km(findings: list[Finding]) -> float:
    """The widest gap between any two of them — what the same-day assertion measures."""
    return max(
        (distance_between(a, b) for i, a in enumerate(findings) for b in findings[i + 1 :]),
        default=0.0,
    )


def cluster(findings: list[Finding], radius_km: float = CLUSTER_RADIUS_KM) -> list[list[Finding]]:
    """Single-linkage geographic clusters, largest first.

    Single-linkage rather than k-means: we do not know how many days a city gets (that is
    the model's call), and k-means would force sights into k groups whether or not the
    geography has k groups in it. Chaining is the right behaviour here — a string of sights
    down one road is one day's walk, however long the string.

    Ungeocoded findings can't be placed, so they are returned as a trailing group of their
    own rather than silently dropped or silently assumed to be central.
    """
    placed = [f for f in findings if f.lat is not None and f.lon is not None]
    unplaced = [f for f in findings if f.lat is None or f.lon is None]

    groups: list[list[Finding]] = []
    for f in placed:
        near = [g for g in groups if any(distance_between(f, other) <= radius_km for other in g)]
        if not near:
            groups.append([f])
            continue
        # f bridges several groups: they were never really separate, so merge them.
        merged = [f, *(x for g in near for x in g)]
        groups = [g for g in groups if g not in near]
        groups.append(merged)

    groups.sort(key=len, reverse=True)
    if unplaced:
        groups.append(unplaced)
    return groups
