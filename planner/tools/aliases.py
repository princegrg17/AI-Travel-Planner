"""What users call places, versus what Wikivoyage calls them.

`corpus.resolve()` is case-insensitive, which handles "jaipur" but not "Bombay" —
verified: Bombay, Bengaluru, Benares, Calcutta and Madras all resolve to `None` against
the raw corpus. Every one of them is a name people actually type, and an unresolved city
is a hard failure at parse time, so this lookup sits on top.

Kept as data, in Python, rather than as a line in the prompt: a rename is not a judgment
call, and asking a model to remember that Benares is Varanasi is paying tokens for a
`dict`.
"""

from __future__ import annotations

#: Old and colloquial names → the corpus title. Not a translation table: only names that
#: refer to *the same place*, so a wrong entry here would be a silent redirect.
CITY_ALIASES: dict[str, str] = {
    "bombay": "Mumbai",
    "bengaluru": "Bangalore",  # the corpus uses the older title
    "benares": "Varanasi",
    "banaras": "Varanasi",
    "kashi": "Varanasi",
    "calcutta": "Kolkata",
    "madras": "Chennai",
    "poona": "Pune",
    "trivandrum": "Thiruvananthapuram",
    "cochin": "Kochi",
    "mysore": "Mysuru",
    "pondicherry": "Puducherry",
    "gurgaon": "Gurugram",
    "simla": "Shimla",
    "new delhi": "Delhi",
}

#: Named routes that mean a specific *set of cities*. "Golden Triangle" is not a region in
#: the corpus and never will be — it is three cities people ask for by one name. Expanding
#: it here keeps it out of Research, which would otherwise have to recall it from training
#: data (i.e. guess).
ROUTE_ALIASES: dict[str, list[str]] = {
    "golden triangle": ["Delhi", "Agra", "Jaipur"],
}

#: Regional shorthand → the corpus's own region title.
REGION_ALIASES: dict[str, str] = {
    "the northeast": "North-Eastern India",
    "northeast india": "North-Eastern India",
    "north east india": "North-Eastern India",
    "the himalayas": "Himalayan North",
    "himalayan north": "Himalayan North",
    "the north": "Himalayan North",
}


def canonical_city(name: str) -> str:
    return CITY_ALIASES.get(name.strip().lower(), name.strip())


def canonical_region(name: str) -> str:
    return REGION_ALIASES.get(name.strip().lower(), name.strip())


def expand_route(name: str) -> list[str] | None:
    return ROUTE_ALIASES.get(name.strip().lower())
