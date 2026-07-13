"""Crawl Wikivoyage's India tree and emit the planner's destination corpus.

    python scripts/crawl_india.py [--max-depth 4] [--refresh]

Walks India -> regions -> states -> cities/parks/other destinations, following the
child lists each page declares, and writes:

    data/india/places.json     one record per destination (hierarchy, intro, transit)
    data/india/listings.json   every POI, flattened, with city/kind/price/coords
    data/india/index.json      crawl summary + counts

Pages are cached under .cache/wikivoyage/, so re-runs are free and offline.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wikivoyage import CACHE_DIR, Place, fetch_batch, parse_page  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "india"

# Page kinds worth keeping. Everything else (phrasebooks, itineraries, topics,
# the odd country page a region links to) is crawl noise.
DESTINATION_KINDS = {"city", "region", "park", "district", "country"}
# Only these expand further; a city's outbound links are POIs and neighbours,
# not children, and following them walks straight out of India.
CONTAINER_KINDS = {"region", "country"}

# Wikivoyage regions link to neighbouring countries and to India-wide topics.
# Anything reachable only through those is out of scope.
BLOCKED = {
    "Nepal", "Bhutan", "Bangladesh", "Pakistan", "Sri Lanka", "China", "Myanmar",
    "Tibet", "Afghanistan", "Maldives", "South Asia", "Asia",
}


def crawl(root: str = "India", max_depth: int = 4, throttle: float = 1.0) -> dict[str, Place]:
    """Breadth-first over the Wikivoyage hierarchy, one API batch per level."""
    places: dict[str, Place] = {}
    seen = {root}
    frontier = [root]

    for depth in range(max_depth + 1):
        if not frontier:
            break
        print(f"\n=== depth {depth}: fetching {len(frontier)} pages ===", flush=True)
        pages = fetch_batch(frontier, throttle=throttle)

        next_frontier: list[str] = []
        for title in frontier:
            text = pages.get(title) or ""
            if not text:
                continue
            place = parse_page(title, text)
            if title != root and place.kind not in DESTINATION_KINDS:
                continue  # not a destination page — drop it, don't expand it

            places[title] = place
            print(
                f"  {title:<40} {place.kind or '?':<8} "
                f"{len(place.listings):>3} listings  {len(place.children):>3} children",
                flush=True,
            )

            # Regions expand into their children. So do the handful of huge cities
            # (Delhi, Mumbai, Kolkata...) that Wikivoyage splits into district
            # subpages — that's where their POIs actually live. Ordinary cities
            # don't expand: their outbound links are neighbours, not children.
            expandable = (
                title == root
                or place.kind in CONTAINER_KINDS
                or (place.kind == "city" and place.children)
            )
            if not expandable:
                continue
            if depth >= max_depth:
                continue
            for child in place.children:
                if child not in seen and child not in BLOCKED:
                    seen.add(child)
                    next_frontier.append(child)

        frontier = next_frontier

    return places


def resolve_hierarchy(places: dict[str, Place]) -> None:
    """Fill in each place's parent from the crawl edges when IsPartOf is missing."""
    for title, place in places.items():
        for child in place.children:
            if child in places and not places[child].parent:
                places[child].parent = title


def prune_to_india(places: dict[str, Place], *, throttle: float = 1.0) -> dict[str, Place]:
    """Drop anything not actually inside India.

    Region pages link to places abroad in prose ("the ruins rival Angkor"), and we
    can't tell those from real children by link position alone. Wikivoyage's own
    breadcrumb can: every destination declares {{IsPartOf|parent}}, so a page is in
    India iff that chain climbs to India. Ancestors we never crawled get fetched
    (batched, cached) so the chain can be followed.
    """
    from wikivoyage import page_status, parent_region  # local: parse-only helpers

    parents: dict[str, str] = {t: p.parent for t, p in places.items()}
    verdict: dict[str, bool] = {"India": True}

    def ancestors_of(title: str) -> list[str]:
        chain, seen = [], set()
        cur = title
        for _ in range(10):  # India's tree is ~5 deep; 10 is a cycle guard
            nxt = parents.get(cur)
            if nxt is None:  # ancestor we haven't fetched yet
                text = fetch_batch([cur], throttle=throttle).get(cur) or ""
                nxt = parents[cur] = parent_region(text)
                if not page_status(text)[0] and not nxt:
                    nxt = ""
            if not nxt or nxt in seen:
                break
            chain.append(nxt)
            seen.add(nxt)
            if nxt == "India":
                break
            cur = nxt
        return chain

    for title in list(places):
        verdict[title] = title == "India" or "India" in ancestors_of(title)

    kept = {t: p for t, p in places.items() if verdict.get(t)}
    dropped = sorted(set(places) - set(kept))
    if dropped:
        print(f"\npruned {len(dropped)} pages outside India, e.g. {dropped[:12]}")
    for place in kept.values():
        place.children = [c for c in place.children if c in kept]
    return kept


def write_corpus(places: dict[str, Place], *, throttle: float = 1.0) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    places = prune_to_india(places, throttle=throttle)
    resolve_hierarchy(places)

    place_records = [
        {
            "title": p.title,
            "kind": p.kind,
            "quality": p.quality,
            "parent": p.parent,
            "intro": p.intro,
            "children": [c for c in p.children if c in places],
            "get_in": p.get_in,
            "get_around": p.get_around,
            "listing_counts": dict(Counter(l.kind for l in p.listings)),
            "url": f"https://en.wikivoyage.org/wiki/{p.title.replace(' ', '_')}",
        }
        for p in sorted(places.values(), key=lambda p: p.title)
    ]

    listings = [
        l.to_dict()
        for p in sorted(places.values(), key=lambda p: p.title)
        for l in p.listings
    ]

    kinds = Counter(p.kind for p in places.values())
    index = {
        "source": "https://en.wikivoyage.org/wiki/India",
        "license": "CC BY-SA 4.0 — Wikivoyage contributors",
        "places": len(places),
        "listings": len(listings),
        "places_by_kind": dict(kinds),
        "listings_by_kind": dict(Counter(l["kind"] for l in listings)),
        "cities_with_listings": sum(
            1 for p in places.values() if p.kind == "city" and p.listings
        ),
        "geocoded_listings": sum(1 for l in listings if "lat" in l),
        "priced_listings": sum(1 for l in listings if "price" in l),
    }

    (OUT_DIR / "places.json").write_text(
        json.dumps(place_records, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (OUT_DIR / "listings.json").write_text(
        json.dumps(listings, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (OUT_DIR / "index.json").write_text(
        json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return index


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-depth", type=int, default=4)
    ap.add_argument("--throttle", type=float, default=0.5)
    ap.add_argument("--refresh", action="store_true", help="drop the page cache first")
    args = ap.parse_args()

    if args.refresh and CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR)

    places = crawl(max_depth=args.max_depth, throttle=args.throttle)
    index = write_corpus(places, throttle=args.throttle)
    print("\n" + json.dumps(index, indent=2))


if __name__ == "__main__":
    main()
