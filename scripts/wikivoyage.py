"""Wikivoyage client + wikitext parsing for the India destination corpus.

Wikivoyage encodes every point of interest as a listing template:

    {{see|name=Amber Fort|lat=26.98|long=75.85|price=₹200|content=...}}

That is the whole reason we source from here rather than free-text web search:
the POIs arrive pre-structured, geocoded, and priced.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

API = "https://en.wikivoyage.org/w/api.php"
USER_AGENT = (
    "india-travel-planner/0.1 (educational multi-agent travel planner; "
    "contact: princegrg17@gmail.com) python-urllib"
)

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache" / "wikivoyage"

# Listing templates that carry a POI. Wikivoyage also uses a generic {{listing}}
# with an explicit type= field, and {{marker}} for map-only pins (no content).
LISTING_KINDS = {"see", "do", "eat", "drink", "buy", "sleep", "go", "listing"}
# A bare {{listing}} with no type= is not a sight. Wikivoyage uses it for consulates,
# hospitals and offices, which is how "United States" ends up ranked as a top thing
# to see in Mumbai. Park these under "other" so nothing plans a day around them.
POI_KINDS = {"see", "do", "eat", "drink", "buy", "sleep", "go", "other"}

# Article-status templates tell us what kind of place a page is without guessing
# from the title. Order matters: a page can carry only one of these.
STATUS_RE = re.compile(
    r"\{\{\s*(?:(outline|usable|guide|star|stub)\s*)?"
    r"(city|region|country|park|district|airport|itinerary|phrasebook|topic|dive guide)"
    r"\s*\}\}",
    re.I,
)
IS_PART_OF_RE = re.compile(r"\{\{\s*IsPartOf\s*\|\s*([^}|]+?)\s*\}\}", re.I)


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------


def _cache_path(page: str) -> Path:
    safe = urllib.parse.quote(page, safe="")
    return CACHE_DIR / f"{safe}.wikitext"


BATCH_SIZE = 40  # api.php accepts 50 titles per query; stay under it


def _get_json(params: dict, *, throttle: float, retries: int = 6) -> dict:
    url = f"{API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        time.sleep(throttle)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            if exc.code in (429, 503) and attempt < retries - 1:
                backoff = 5 * (2**attempt)  # WMF wants a real cool-off, not 1s
                print(f"    HTTP {exc.code}; backing off {backoff}s", flush=True)
                time.sleep(backoff)
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
            time.sleep(5 * (2**attempt))
    return {}


def fetch_batch(titles: list[str], *, throttle: float = 1.0) -> dict[str, str]:
    """Fetch many pages in one API call. Caches each, including misses (empty file).

    Batching is not just a speed trick — one request per page gets us rate-limited
    (HTTP 429) well before the crawl finishes.
    """
    wanted = [t for t in titles if not _cache_path(t).exists()]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    for i in range(0, len(wanted), BATCH_SIZE):
        chunk = wanted[i : i + BATCH_SIZE]
        payload = _get_json(
            {
                "action": "query",
                "prop": "revisions",
                "rvprop": "content",
                "rvslots": "main",
                "titles": "|".join(chunk),
                "format": "json",
                "formatversion": "2",
                "redirects": "1",
            },
            throttle=throttle,
        )
        query = payload.get("query", {})

        # A redirect means we asked for "Bombay" and got back "Mumbai"; cache the
        # answer under BOTH names so the requested title resolves on re-run.
        aliases: dict[str, list[str]] = {}
        for r in query.get("redirects", []):
            aliases.setdefault(r["to"], []).append(r["from"])
        for n in query.get("normalized", []):
            aliases.setdefault(n["to"], []).append(n["from"])

        for page in query.get("pages", []):
            title = page.get("title", "")
            if page.get("missing") or page.get("invalid"):
                text = ""
            else:
                revs = page.get("revisions") or [{}]
                text = revs[0].get("slots", {}).get("main", {}).get("content", "")
            for name in [title, *aliases.get(title, [])]:
                _cache_path(name).write_text(text, encoding="utf-8")

        # Titles the API never mentioned (bad chars, etc.) — cache as misses so we
        # don't re-request them forever.
        for t in chunk:
            if not _cache_path(t).exists():
                _cache_path(t).write_text("", encoding="utf-8")

    return {t: (_cache_path(t).read_text(encoding="utf-8") or "") for t in titles}


def fetch_wikitext(page: str, *, throttle: float = 1.0) -> str | None:
    """Raw wikitext for one page, cached on disk. None if the page doesn't exist."""
    cached = _cache_path(page)
    if not cached.exists():
        fetch_batch([page], throttle=throttle)
    return cached.read_text(encoding="utf-8") or None


# --------------------------------------------------------------------------
# Wikitext parsing
# --------------------------------------------------------------------------


def strip_markup(text: str) -> str:
    """Wikitext -> readable plain text. Good enough for prose we feed to an LLM."""
    text = re.sub(r"<ref[^>]*?/>", "", text)
    text = re.sub(r"<ref.*?</ref>", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    # [[target|label]] -> label ; [[target]] -> target
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]+)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s+([^\]]+)\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\]", "", text)
    text = re.sub(r"'{2,5}", "", text)  # bold/italic
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)  # leftover simple templates
    return re.sub(r"[ \t]+", " ", text).strip()


def iter_templates(text: str):
    """Yield raw `{{...}}` bodies, brace-depth aware so nested templates survive."""
    depth, start = 0, None
    i = 0
    while i < len(text) - 1:
        pair = text[i : i + 2]
        if pair == "{{":
            if depth == 0:
                start = i
            depth += 1
            i += 2
            continue
        if pair == "}}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                yield text[start + 2 : i]
                start = None
            i += 2
            continue
        i += 1


def split_params(body: str) -> list[str]:
    """Split a template body on top-level `|` only (ignoring nested {{ }} and [[ ]])."""
    parts, buf, curly, square = [], [], 0, 0
    i = 0
    while i < len(body):
        pair = body[i : i + 2]
        if pair == "{{":
            curly += 1
        elif pair == "}}" and curly:
            curly -= 1
        elif pair == "[[":
            square += 1
        elif pair == "]]" and square:
            square -= 1
        if body[i] == "|" and not curly and not square:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(body[i])
        i += 1
    parts.append("".join(buf))
    return parts


def parse_template(body: str) -> tuple[str, dict[str, str]]:
    parts = split_params(body)
    name = parts[0].strip().lower()
    params: dict[str, str] = {}
    for positional, part in enumerate(parts[1:], start=1):
        key, sep, value = part.partition("=")
        if sep:
            params[key.strip().lower()] = value.strip()
        else:
            params[str(positional)] = part.strip()
    return name, params


@dataclass
class Listing:
    city: str
    kind: str  # see | do | eat | drink | buy | sleep | go
    name: str
    description: str = ""
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    price: str = ""
    hours: str = ""
    phone: str = ""
    url: str = ""

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in ("", None)}


def _as_float(value: str) -> float | None:
    try:
        return round(float(value.strip()), 6)
    except (TypeError, ValueError):
        return None


def parse_listings(page: str, wikitext: str) -> list[Listing]:
    out: list[Listing] = []
    for body in iter_templates(wikitext):
        name, p = parse_template(body)
        if name not in LISTING_KINDS:
            continue
        kind = (p.get("type") or "other").lower() if name == "listing" else name
        title = strip_markup(p.get("name", ""))
        # A name that is only markup (a bare link, an image) leaves nothing behind;
        # such a listing has no identity worth planning around.
        if kind not in POI_KINDS or not title:
            continue
        out.append(
            Listing(
                city=page,
                kind=kind,
                name=title,
                description=strip_markup(p.get("content", "")),
                address=strip_markup(p.get("address", "")),
                lat=_as_float(p.get("lat", "")),
                lon=_as_float(p.get("long", "")),
                price=strip_markup(p.get("price", "")),
                hours=strip_markup(p.get("hours", "")),
                phone=strip_markup(p.get("phone", "")),
                url=p.get("url", "").strip(),
            )
        )
    return out


def page_status(wikitext: str) -> tuple[str, str]:
    """(kind, quality) e.g. ("city", "guide"). Kind is "" when the page declares none."""
    m = STATUS_RE.search(wikitext)
    if not m:
        return "", ""
    return m.group(2).lower(), (m.group(1) or "").lower()


def parent_region(wikitext: str) -> str:
    m = IS_PART_OF_RE.search(wikitext)
    return m.group(1).strip().replace("_", " ") if m else ""


def section(wikitext: str, heading: str) -> str:
    """Body of a top-level or second-level section, e.g. "Cities" or "Get around"."""
    pattern = re.compile(
        rf"^=={{1,2}}\s*{re.escape(heading)}\s*=={{1,2}}\s*$(.*?)(?=^==[^=])",
        re.I | re.M | re.S,
    )
    m = pattern.search(wikitext)
    return m.group(1) if m else ""


def linked_destinations(wikitext: str) -> list[str]:
    """Destination page titles linked from a section, in order, de-duplicated.

    Region pages list children either as bare `* [[Delhi]] — desc` bullets or as
    `{{marker|name=[[Delhi]]|...}}` / regionlist rows, so we take every wikilink
    and let the caller filter by what actually resolves to a destination page.
    """
    seen: dict[str, None] = {}
    for target in re.findall(r"\[\[([^\]|#]+)(?:\|[^\]]*)?\]\]", wikitext):
        target = target.strip().replace("_", " ")
        if not target or ":" in target:  # skip File:, Category:, Wikipedia: ...
            continue
        seen.setdefault(target, None)
    return list(seen)


@dataclass
class Place:
    title: str
    kind: str
    quality: str
    parent: str
    intro: str = ""
    children: list[str] = field(default_factory=list)
    listings: list[Listing] = field(default_factory=list)
    get_in: str = ""
    get_around: str = ""


def intro_text(wikitext: str, limit: int = 600) -> str:
    body = re.split(r"^==", wikitext, maxsplit=1, flags=re.M)[0]
    text = strip_markup(body)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text[:limit]


def parse_page(title: str, wikitext: str) -> Place:
    kind, quality = page_status(wikitext)
    children: list[str] = []
    for heading in ("Regions", "States", "Cities", "Other destinations", "Districts"):
        children += linked_destinations(section(wikitext, heading))
    return Place(
        title=title,
        kind=kind,
        quality=quality,
        parent=parent_region(wikitext),
        intro=intro_text(wikitext),
        children=list(dict.fromkeys(children)),
        listings=parse_listings(title, wikitext),
        get_in=strip_markup(section(wikitext, "Get in"))[:1500],
        get_around=strip_markup(section(wikitext, "Get around"))[:1500],
    )
