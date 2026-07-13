# Architecture — AI Travel Planner for India (Multi-Agent System)

Companion to [context.md](context.md). That file says *what* we're building; this one says *how*.

The planner covers **all of India**, and its destination knowledge is not invented by the model — it is crawled from Wikivoyage's India tree into a local corpus (§6) before any agent runs.

## 1. Stack

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | Best ecosystem for LLM tooling |
| Planning provider | Claude API (`anthropic` SDK) | Native tool use, structured outputs |
| Review provider | Gemini API (`google-genai` SDK) | **Different model family from the author** — see below |
| Orchestrator model | `claude-opus-4-8` | Planning + synthesis need the strongest reasoning |
| Worker models | `claude-sonnet-5` | Research/logistics/budget are bounded tasks |
| Review model | `gemini-3.1-pro-preview` | Cross-family critic; must be at least as strong as the author. **Pinned, not `-latest`** — a floating alias can swap the critic's model without a code change, which is how a broken-fixture suite quietly starts passing (§8). `gemini-2.5-pro` is closed to new API keys and 404s. |
| Validation | Pydantic v2 | Typed contracts between agents |
| Destination data | **Wikivoyage India corpus** (crawled, local) | Real, geocoded, priced POIs for the whole country — see §6 |
| Tools | Corpus search, intercity transit table, FX rates, web search | Real data where cheap, fixtures where not |
| Currency | INR (₹) throughout | The trips are in India; foreign budgets are converted at parse time |
| Entry point | CLI (`python -m planner "…"`) | Keep the surface small; a web UI is a later skin |

Everything runs in one process. There is no message bus, no queue, no external state store — agent handoffs are plain Python function calls passing typed objects.

### Why two providers

The Review agent is the only thing standing between a plausible-looking itinerary and the user, so it is the one place where correlated failure is most expensive. A Claude critic reviewing a Claude author shares training data, shares tokenizer quirks, and — most importantly — shares blind spots: the same ₹60,000-budget arithmetic slip that Opus makes when writing is the slip Opus is least likely to notice when reading. Running the critic on **Gemini** decorrelates those errors. If Claude confidently invents a fort, Gemini has no stake in that invention.

This is the same reason we don't let the author grade itself in-context (§2) — one more step in the same direction. The cost is a second SDK and a second contract to maintain; §4 keeps that contained behind one interface.

### Provider boundary

Both providers sit behind a single thin protocol in `llm/`, so agents never import an SDK directly:

```python
class LLM(Protocol):
    def complete(self, *, system: str, user: str,
                 schema: type[BaseModel], tools: list[Tool] | None = None) -> BaseModel: ...

ClaudeLLM(model="claude-opus-4-8")   # tool use + structured output
GeminiLLM(model="gemini-3.1-pro-preview")  # structured output via response_schema
```

Each adapter is responsible for turning our Pydantic model into that provider's native structured-output mechanism — Anthropic via a tool-shaped JSON schema, Gemini via `response_schema` / `response_mime_type="application/json"` — and for parsing the result back. Agent code sees only `LLM` and Pydantic. Swapping the Review model to a third provider should be a one-line change in `graph.py`.

Two API keys are required: `ANTHROPIC_API_KEY` and `GOOGLE_API_KEY`. Missing either fails fast at startup, not halfway through a run.

## 2. Topology

**Orchestrator-worker with a review loop.** The Orchestrator is the only agent that talks to the user, and the only one that sees the whole picture. Workers are stateless and see only the slice of the request they need.

```
          user request (free text)
                   │
                   ▼
        ┌──────────────────────┐
        │  Orchestrator Agent  │◄──────────────┐
        └──────────┬───────────┘               │
                   │ TripConstraints           │ revision
                   │                           │ instructions
     ┌─────────────┼─────────────┐             │
     ▼             ▼             ▼             │
┌─────────┐  ┌───────────┐  ┌─────────┐        │
│Research │  │ Logistics │  │ Budget  │        │
│  Agent  │  │   Agent   │  │  Agent  │        │
└────┬────┘  └─────┬─────┘  └────┬────┘        │
     │ Findings    │ LogisticsPlan│ BudgetPlan │
     └─────────────┼─────────────┘             │
                   ▼                           │
        ┌──────────────────────┐               │
        │  Orchestrator: draft │               │
        │      Itinerary       │               │
        └──────────┬───────────┘               │
                   ▼                           │
        ┌──────────────────────┐   FAIL        │
        │    Review Agent      │───────────────┘
        │   ⟨Gemini⟩           │
        └──────────┬───────────┘
                   │ PASS
                   ▼
            final Itinerary

  everything above the Review box runs on Claude;
  the Review box is the provider boundary.
```

### Why this shape
- **Research and Budget are genuinely independent** of each other given the constraints, so they run concurrently.
- **Logistics depends on Research** — you can't sequence days or pick neighborhoods until you know which places are in play. So the fan-out is two-phase, not one.
- **Review is a separate agent on a different model family, not a prompt suffix.** A model grading its own draft in the same context is a poor critic; a model grading its own *family's* draft is a better one, but still shares blind spots. Fresh context, adversarial framing, different provider.

Concretely: Phase A runs Research and Budget (budget *envelope* only) in parallel; Phase B runs Logistics with Research's output in hand; Phase C re-runs Budget to cost the *actual* plan.

## 3. Data Contracts

These Pydantic models are the interfaces. Agents are swappable as long as they honor them.

```python
class TripConstraints(BaseModel):
    region: str | None               # "Rajasthan" — a Wikivoyage region/state, when named
    duration_days: int               # 7
    cities: list[str]                # ["Jaipur", "Udaipur", "Jodhpur"]; MAY be empty
    budget_inr: Decimal              # 60000 — always INR; see currency_note
    currency_note: str | None        # "user said $700; converted at ₹83/USD"
    preferences: list[str]           # ["forts", "street food"]
    avoidances: list[str]            # ["crowds"]
    unstated: list[str] = []         # things the user never said; assumptions live here

class Finding(BaseModel):
    city: str                        # must be a title in the corpus
    name: str
    kind: Literal["neighborhood", "sight", "food", "experience", "lodging"]
    priority: Literal["must_do", "nice_to_have"]
    crowd_level: Literal["low", "medium", "high"]
    est_cost_inr: Decimal
    lat: float | None; lon: float | None    # from the corpus; drives day clustering
    why_it_fits: str                 # must cite a preference from TripConstraints
    source: str                      # Wikivoyage URL — required, not optional

class DayPlan(BaseModel):
    day: int
    city: str
    lodging_area: str
    blocks: list[Block]              # morning/afternoon/evening, each -> Finding + travel_minutes
    intercity_transit: Transit | None  # e.g. overnight train Jaipur -> Jodhpur

class BudgetPlan(BaseModel):
    stay: Decimal; transport: Decimal; food: Decimal; activities: Decimal
    total: Decimal                   # INR
    over_budget: bool
    swaps: list[Swap]                # {drop: Finding, add: Finding, saves_inr: …}

class Itinerary(BaseModel):
    constraints: TripConstraints
    days: list[DayPlan]
    budget: BudgetPlan
    summary: str

class ReviewResult(BaseModel):
    passed: bool
    checks: list[Check]              # {name, passed, evidence}
    revision_instructions: str | None
```

The `why_it_fits` and `evidence` fields exist to force the models to ground their claims — they make hallucinated recommendations visible at review time instead of at trip time.

## 4. Agents

### Orchestrator (`agents/orchestrator.py`)
Two distinct jobs, two separate LLM calls:

1. **Parse** — free text → `TripConstraints`. Structured output, no tools. Anything the user didn't say (travel dates, pace, dietary needs) goes into `unstated` rather than being silently invented.
2. **Synthesize** — `Findings + LogisticsPlan + BudgetPlan` → `Itinerary`. This is where trade-offs get resolved: when Budget says drop the lake-view haveli in Udaipur and Logistics says the cheaper guesthouse adds 40 minutes of daily transit, the Orchestrator decides.

It also owns the revision loop (§5). It never calls web search itself.

### Destination Research (`agents/research.py`)
Tools: `corpus.find`, `corpus.cities_in`, `corpus.coverage`, `web_search`. Emits `list[Finding]`.

**Every Finding must come from the corpus** and carry its Wikivoyage `source` URL. This is the single strongest anti-hallucination lever in the system: the model is selecting from 19,820 real POIs, not recalling Indian attractions from training data. When the user names a region but no cities ("Kerala", "the Northeast"), this agent calls `cities_in` and picks — checking `coverage` so it doesn't commit a day to a town the corpus barely knows.

Prompt pushes hard on the avoidance list — for "hate crowds" it is explicitly told to prefer early-morning slots (the Taj at sunrise), secondary sites over headline ones (Jaigarh over Amber), and to set `crowd_level` honestly rather than optimistically. Must return at least 2 `must_do` items per city.

### Logistics (`agents/logistics.py`)
Tools: `corpus.find(kind="sleep")`, `corpus.intercity`, `corpus.city_center`, `haversine_km`. Consumes `Findings`, emits `list[DayPlan]`.

Hard rules encoded in the prompt and re-checked in code: nights must sum to `duration_days`, no day may exceed 90 minutes of intra-city transit, and an intercity hop consumes the day it happens on unless it's an overnight train. Because Findings carry lat/long, day-building is a real geographic clustering problem, not a vibe — all the Amber/Jaigarh/Nahargarh hill forts land on one day because they are within 2 km of each other.

India-specific rules the prompt encodes: overnight trains are a feature, not a compromise (they save a hotel night and a day); a >800 km hop should fly rather than eat 20 hours of a 7-day trip.

### Budget (`agents/budget.py`)
Tools: `corpus.nightly_rate`, `corpus.meal_cost`, `parse_price_inr`, `fx_convert`. Runs twice — once to hand down a per-category envelope, once to cost the real plan and emit `swaps`.

Costs come from the median of the city's **actual** Wikivoyage listings (Jaipur ₹1,899/night median, ₹1,200 at the budget end; Jodhpur ₹500), so "is this affordable" is answered against real prices. Where a city's listings carry no prices, the tools return `None` and the agent must say so rather than guess.

Swaps are *proposals*, not edits. Budget never mutates the itinerary; it hands options to the Orchestrator. This keeps a single writer for the plan.

### Review (`agents/review.py`) — **Gemini**
The one agent on the other provider. No tools. Gets the `Itinerary` (serialized to JSON) and the original **raw user string** — not the parsed constraints — so it can catch parse errors, which are otherwise invisible to every downstream agent.

Runs the six checks from context.md as discrete assertions, each with `evidence` pointing at the day or line item that satisfies it. Mechanical checks (day count, budget total, both cities present) are *also* asserted in plain Python; the LLM is only trusted for the judgment calls (does this actually match "food + temples"? is this realistically paced?).

Cross-provider specifics:
- **Fully self-contained input.** Gemini sees no Claude conversation history, no tool transcripts, no intermediate agent chatter — just `(raw_request, itinerary_json)`. This is a feature, not a limitation: the critic evaluates the artifact a user would receive, not the reasoning that produced it.
- **Structured output via `response_schema`.** `ReviewResult` is emitted through Gemini's native JSON-schema mode. Gemini's schema dialect is narrower than Anthropic's — no `anyOf` on some paths, weaker `Literal` support — so `ReviewResult` deliberately uses only flat primitives, enums, and lists of flat objects. **Keep it that way**; it's why `ReviewResult` is the simplest contract in §3.
- **Prompt is provider-specific.** `prompts/review.gemini.md` is tuned separately from the Claude prompts and should not be assumed portable. Its framing is adversarial: *find what is wrong with this plan*, with a pass only when every check has cited evidence.
- **Failure is fail-closed.** If the Gemini call errors, times out, or returns unparseable JSON after one retry, we do **not** silently pass the itinerary. We fall back to the Python-only mechanical checks and ship with an explicit caveat that the judgment checks did not run.

## 5. The Revision Loop

```python
for attempt in range(MAX_REVISIONS + 1):     # MAX_REVISIONS = 2
    itinerary = orchestrator.synthesize(findings, logistics, budget, feedback)
    result = review.check(itinerary, raw_request)
    if result.passed:
        return itinerary
    feedback = result.revision_instructions
return itinerary.with_caveats(result.failed_checks)   # honest partial > silent failure
```

Bounded at two revisions. If it still fails, we ship the plan **with the failed checks shown to the user** rather than looping forever or pretending it passed. A user who knows the plan is $200 over budget is better served than one who is told it's fine.

Cheap targeting: `revision_instructions` names which agent's output was deficient, so a budget-only failure re-runs Budget and re-synthesizes rather than redoing all research.

## 6. Tools & Data

The destination knowledge is **not fixtures and not model memory** — it is a crawl of Wikivoyage's India tree, taken once and queried locally.

### The corpus

`scripts/crawl_india.py` walks `India → regions → states → cities → districts`, following each page's declared children, and parses every POI out of the wikitext. Wikivoyage encodes points of interest as templates, which is the whole reason we source from it:

```
{{see|name=Amber Fort|lat=26.985|long=75.851|price=₹100|content=This massive fort-palace...}}
{{eat|name=Gangaur Sweets|address=J-32, Subash Marg|price=₹180-580 per order|...}}
```

So POIs arrive pre-structured, geocoded, priced and attributed — no scraping of prose, no hallucinated restaurants. What one crawl yields:

| | |
|---|---|
| Places | **1,460** — 1 country, 220 regions/states, 1,078 cities, 103 parks, 58 city districts |
| POIs | **19,820** — 7,953 see · 4,847 sleep · 3,166 eat · 1,438 do · 1,052 buy · 689 drink |
| Geocoded | 9,801 (lat/long → day clustering, distance checks) |
| Priced | 3,257 (real ₹ figures → the Budget agent's inputs) |

Two crawl subtleties, both learned the hard way:

- **Scope is enforced by breadcrumb, not by blocklist.** Region pages link abroad in prose ("ruins that rival Angkor"), and link position can't distinguish that from a real child — a naive crawl drags in Bangkok, Bali and Monaco. Every Wikivoyage page declares `{{IsPartOf|parent}}`, so we keep a page only if that chain climbs to India. That prunes ~270 pages.
- **The biggest cities are district-split.** Delhi's and Mumbai's own pages hold almost no POIs; the food and hotels live on `Delhi/Paharganj`-style subpages. We descend into those and roll them up under the parent, or a search for restaurants in Delhi returns nothing.

Pages are cached under `.cache/wikivoyage/`, so re-runs are free and offline. The crawl is polite: batched 40 titles per API call (one request per page gets you HTTP 429 long before India is done).

### Tool surface

`planner/tools/corpus.py` is what the agents actually call:

| Tool | Backing | Notes |
|---|---|---|
| `find(city, kind=, query=, max_price_inr=)` | corpus POIs | The Research agent's main tool. Ranks by keyword, then by having coords + a real description. |
| `cities_in(region)` | corpus hierarchy | Lets a user say "Kerala" and get cities. Skips stub pages with too few POIs to fill a day. |
| `nightly_rate(city)` / `meal_cost(city)` | median of real `price=` fields | The Budget agent costs against actual listings, not invented bands. |
| `intercity(a, b)` | POI-derived city centroids | Distance + mode: taxi <30 km, day train <300, overnight train <800, flight beyond. |
| `parse_price_inr(text, traveler=)` | — | "Rs. 50-100" → ₹75, "US$15" → ₹1320, "free" → 0. Wikivoyage prices are free text. |
| `listing.cost_for(traveler)` | dual-rate parsing | **Indian monuments charge foreigners 5-10×.** Amber Fort is ₹100 resident / ₹500 foreigner. |
| `web_search` | Claude server-side web search | Secondary. Only for what a crawl can't know: closures, festival dates, current fares. |

`intercity` is a heuristic, not a booking API — straight-line km scaled 1.3 for routing, then broad time and cost bands. That is a deliberate scope choice: the interesting problem here is agent coordination, not seat inventory. Each tool sits behind a thin interface, so a real IRCTC or hotel API can replace it without touching agent code.

### Coverage is uneven, and the agents must know it

Wikivoyage is volunteer-written: Kolkata has 367 sights, a small town may have four, and some cities' `eat` listings carry no prices at all (`meal_cost` returns `None`). `coverage(city)` exposes this, and agents are required to check it before committing a day to a place — planning around a city we know six things about is how an itinerary turns into fiction. Thin coverage is a reason to pick a different city or to fall back to `web_search`, not a reason to invent.

## 7. Layout

```
scripts/
  wikivoyage.py         # API client + wikitext/listing-template parsing
  crawl_india.py        # the crawl: India -> regions -> cities -> districts
planner/
  __main__.py           # CLI
  graph.py              # phase sequencing + revision loop (§5); wires models to agents
  models.py             # §3 contracts
  llm/
    base.py             # LLM protocol (§1)
    claude.py           # anthropic adapter — tool use + structured output
    gemini.py           # google-genai adapter — response_schema
  agents/
    orchestrator.py  research.py  logistics.py  budget.py   # Claude
    review.py                                               # Gemini
  tools/
    corpus.py           # the Wikivoyage query layer (§6) — the main tool surface
    web.py  fx.py
  prompts/
    orchestrator.md  research.md  logistics.md  budget.md   # Claude-tuned
    review.gemini.md                                        # Gemini-tuned; not portable
data/india/
  places.json           # 1,460 destinations: hierarchy, intro, get_in/get_around
  listings.json         # 19,820 POIs: kind, name, description, lat/long, ₹price
  index.json            # crawl summary + counts
.cache/wikivoyage/      # raw wikitext, so re-crawls are free and offline
tests/
  test_corpus.py        # price parsing, region->city resolution, district rollup
  test_contracts.py     # schema round-trips, both providers' schema dialects
  test_llm_adapters.py  # each adapter returns a valid Pydantic object; Gemini fail-closed path
  test_review.py        # mechanical checks, incl. known-bad itineraries
  test_e2e.py           # the Rajasthan request, asserted against the 6 review checks
```

Prompts live in files, not string literals. They are the primary thing you'll iterate on, and they deserve a diff. The `.gemini` suffix on the review prompt is a reminder that it is tuned against a specific model and should not be copy-pasted into a Claude agent.

## 8. Failure Modes We Design Against

- **Hallucinated places** → the corpus is the fix. Findings are *selected* from 19,820 real Wikivoyage POIs, not recalled; `Finding.source` is required, not optional, and Review rejects any Finding whose name doesn't appear in the corpus. A Gemini critic has no loyalty to a Claude invention.
- **Thin coverage mistaken for no coverage** → Wikivoyage is uneven (§6). Agents check `coverage(city)` before committing a day to a place; a town with four listings is a reason to pick elsewhere or to `web_search`, never to invent.
- **Stale corpus** → the crawl is a snapshot with a `lastedit` per listing. Prices drift, places close. Anything time-sensitive (fares, festival dates, closures) is a `web_search` question, not a corpus question.
- **Budget drift** → Budget runs *after* the real plan exists, not just as an upfront envelope. Python asserts the total independent of the LLM's arithmetic.
- **Foreigner pricing** → Indian monuments charge foreigners 5-10× the resident rate (Amber Fort: ₹100 vs ₹500). Read the resident rate for a foreign traveller and the activities budget is understated fivefold — and **no downstream check can catch it**, because every number stays self-consistent. `TripConstraints.traveler_type` picks the rate; `checks.py` asserts it.
- **Sycophantic review** → separate agent, fresh context, adversarial prompt, **different model family**, plus mechanical assertions no LLM can talk its way past.
- **Correlated blind spots** → the whole reason Review is on Gemini (§1). Watch for the failure mode where Review passes everything: if the pass rate on deliberately-broken fixture itineraries drops, the critic has gone soft and `prompts/review.gemini.md` needs work.
- **Provider outage / schema drift** → fail-closed (§4). A dead Gemini endpoint degrades us to mechanical-checks-only with a visible caveat; it never silently becomes a rubber stamp. Adapters are pinned to SDK versions and covered by `test_llm_adapters.py`.
- **Infinite revision** → hard cap at 2, then ship with caveats.
- **Silent constraint loss** → Review sees the raw request, so a mis-parse ("5 days" read as 5 nights) surfaces.
- **Runaway cost** → per-run tool-call and token budget; workers are Sonnet, not Opus. Review is a single tool-free call on a JSON blob, so the second provider adds negligible spend.

## 9. Build Order

0. **The corpus** — `scripts/crawl_india.py`, then `planner/tools/corpus.py`. ✅ *Done.* Build this first: it is the ground truth every other agent is graded against, and it is the thing that makes the planner about India rather than about the model's memory of India.
1. `models.py` — the contracts are the design. Verify `ReviewResult` round-trips through *both* schema dialects before going further.
2. `llm/` adapters — `ClaudeLLM` and `GeminiLLM` behind one protocol, each proven against a trivial schema.
3. Review agent + `test_review.py`, fed hand-written bad itineraries. **Build the critic first**; it's your test harness for everything after, and it's the riskiest integration.
4. Orchestrator parse step.
5. Research → Logistics → Budget, one at a time, each verified against a stubbed rest-of-pipeline.
6. Synthesis + revision loop.
7. E2E on the canonical Rajasthan request, plus a region-only request ("5 days in Kerala") where the planner must choose the cities itself.
