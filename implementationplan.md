# Implementation Plan — AI Travel Planner (India)

Executable expansion of [architecture.md](architecture.md) §9. Read [context.md](context.md) for the *what*, architecture.md for the *how*, this for the *in what order, and how do I know it worked*.

**Scope: all of India.** All destination data comes from [Wikivoyage](https://en.wikivoyage.org/wiki/India) — no mock fixtures.

**Status:** Phases 1, 0, 2, 3, 4, 5, 6, 7, 8 and 9 are **done and shipped** — corpus, skeleton, contracts, adapters, the Review agent, parsing, Destination Research, Logistics, Budget, and the revision loop. The pipeline closes: `python -m planner "<request>"` runs end to end. Phase 10 (polish, regressions, cost) is not started. The numbers below are the real corpus, not targets.

## Canonical request

> "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. Love forts and street food, hate crowds."

Five constraint types (destination, duration, cities, budget, preferences, avoidances), six review checks.

Two things this request is chosen to stress:

- **The budget must bind.** ₹60,000 over 7 days across three cities is comfortable but not limitless; a budget that never binds means the Budget agent is never actually tested.
- **The planner must handle a region, not just a city list.** `"5 days in Kerala on ₹40,000"` names no cities at all — Research has to choose them from the corpus. That is the whole-of-India requirement, and it is a regression test (Phase 10), not an afterthought.

---

## The data source

### What Wikivoyage actually gives us

Checked against the real pages, because the obvious assumption is wrong:

| Page | Contains | Useful for |
|---|---|---|
| `/wiki/India` | Regions, city list, **Get around** (trains, buses, planes, rickshaws), Stay safe. Its "Costs" section has **no numbers** — just "budget" vs "mid-range to splurge". | Region structure, intercity transport modes. **Not prices.** |
| `/wiki/Jaipur`, `/wiki/Varanasi`, … (1,078 cities) | **See / Do / Eat / Sleep / Buy / Drink** as structured listing templates: name, address, phone, hours, **coordinates**, **₹ prices**. | Everything else. This is the real source. |

A listing is a MediaWiki template, not prose — which is the whole reason this source is worth crawling:

```
{{see|name=Amber Fort|lat=26.985486|long=75.851345|hours=8AM-6PM
  |price=₹100/20 for Indian adult/student and ₹500/100 for foreign adult/student
  |content=This massive fort-palace complex...}}
```

One line yields coordinates (→ geographic clustering), price (→ budget), hours (→ scheduling), and a dual Indian/foreigner rate (→ a pricing subtlety that must not be got wrong).

### Consequences for the architecture

1. **`data/*.json` fixtures are gone.** Replaced by a crawled, cached Wikivoyage corpus in `data/india/`. Agents query it through `planner/tools/corpus.py`.
2. **Coordinates are free.** 9,801 listings carry lat/long, so Logistics does *real* haversine clustering instead of asking an LLM to guess what's near what. This upgrades the weakest part of the original design.
3. **Prices are real.** `nightly_rate()` and `meal_cost()` return the median of a city's actual listings (Jaipur ₹1,899/night; Jodhpur ₹500), not a hand-written band.
4. **Currency is ₹.** Foreign-currency budgets convert once, at parse time.
5. **We crawl once, cache forever.** No live HTTP during a planning run — runs must be deterministic and fast. Web search stays available to Research for what a crawl can't know: closures, festival dates, current fares.

### Licensing

Wikivoyage is CC BY-SA 4.0. Every `Finding.source` carries its Wikivoyage page URL; the license is noted in the README. Non-negotiable, and free — the field already exists.

---

## Guiding rules

1. **Every phase ends with something runnable.** Not "the code exists" — "this command works."
2. **Build the critic before the thing it criticizes.** Phases 2–4 produce a working Review agent with nothing to review. Intentional: it's the riskiest integration (cross-provider) and the test harness for everything after.
3. **Stub the neighbors.** Each agent is built against hand-written inputs and a stubbed downstream, so a bug in Research never looks like a bug in Logistics.
4. **Track cost and latency from Phase 3 on.** They only get worse; you want the baseline.

---

## Phase 1 — Wikivoyage Ingestion ✅ DONE

**The phase the mock-data plan didn't have.** Everything downstream is only as good as this corpus, which is why it went first — ahead of even the skeleton.

### Built
- `scripts/wikivoyage.py` — MediaWiki API client + wikitext parsing. **Stdlib `urllib`**, no `requests`/`mwparserfromhell` dependency. Brace-depth-aware template parser, because a regex over `{{...}}` breaks on nested templates inside `content=`.
- `scripts/crawl_india.py` — breadth-first over `India → regions → states → cities → districts`, following each page's declared children.
- `planner/tools/corpus.py` — the query layer every agent calls.
- `tests/test_corpus.py` — 44 tests.

### What it produced

| | |
|---|---|
| Places | **1,460** — 1 country, 220 regions/states, 1,078 cities, 103 parks, 58 city districts |
| POIs | **19,820** — 7,953 see · 4,847 sleep · 3,166 eat · 1,438 do · 1,052 buy · 689 drink |
| Geocoded | 9,801 |
| With parsed ₹ prices | 3,257 |
| Dual-rate (foreigner) prices | 108 |

### Three traps, all hit, all fixed

Each of these would have silently corrupted the corpus, and none is visible from a spot-check of the output:

1. **The crawl walks out of India.** Region pages link abroad *in prose* ("ruins that rival Angkor"), and link position cannot distinguish that from a real child — the first run pulled in Bangkok, Bali, Angkor and Monaco. A blocklist of neighbouring countries does not fix this; you cannot enumerate everywhere a wiki might link. **Fix:** every Wikivoyage page declares `{{IsPartOf|parent}}`, so keep a page only if that breadcrumb chain climbs to India. Pruned ~270 pages, and it's principled rather than a patch.
2. **The biggest cities look empty.** Delhi's own page has 31 POIs; Mumbai's has few. Wikivoyage splits its largest cities into *district subpages* — the food and hotels live on `Delhi/Paharganj`. A city-level crawl finds almost nothing in exactly the cities users ask for most. **Fix:** descend into districts and roll them up under the parent. Delhi went 31 → 222 sights + 69 hotels.
3. **Consulates ranked as top sights.** A bare `{{listing}}` with no `type=` is used for consulates, hospitals and offices — so "United States" was Mumbai's #1 thing to see. **Fix:** untyped listings are parked under `other`, never `see`.

### Dual pricing — the one that matters most

Indian monuments charge foreigners 5–10×. Amber Fort is **₹100 for an Indian and ₹500 for a foreigner**; Badami is ₹25 vs ₹300. Take the first number in the price string and a foreign traveller's activity budget is understated fivefold — and **nothing downstream can catch it**, because every number stays self-consistent. Review would pass it.

`parse_price_inr(text, traveler=...)` reads both sides. Wikivoyage writes them in every order, so this is not a one-line regex:

| Raw `price=` | resident | foreigner |
|---|---|---|
| `₹50 for Indians, ₹300 for foreigners` | ₹50 | ₹300 |
| `₹300 for foreigners and ₹25 for Indians` | ₹25 | ₹300 |
| `₹100/450 for Indians/foreigners` | ₹100 | ₹450 |
| `₹100/20 for Indian adult/student and ₹500/100 for foreign adult/student` | ₹100 | ₹500 |
| `₹200` | ₹200 | ₹200 |
| `varies` | `None` | `None` |

Matching each number to its *nearest* audience label fails — in `"₹50 for Indians, ₹300 for foreigners"`, ₹300 sits closer to "Indians" than ₹50 does, across the comma. Numbers bind to labels **within a clause**, not by distance.

**Rule: when the parse is ambiguous, return `None` and keep the raw string. Never guess a number.** A missing price is recoverable; an invented one silently corrupts every budget downstream. Where the *source itself* is contradictory — one hotel lists "₹15,000-22,000, ₹400-525 for foreigners", where the second figure is plainly USD mis-tagged — we charge the **higher** price, because under-costing is the direction that breaks a trip.

### Exit criteria — all met
- `python scripts/crawl_india.py` produces the corpus; re-runs are cache-served and offline.
- Amber Fort round-trips: coords `26.985, 75.851`; resident ₹100; **foreigner ₹500**.
- No foreigner rate is ever below its resident rate (asserted across all 19,820 listings).
- Zero non-Indian countries in the corpus (asserted).
- `Delhi` resolves to >100 sights — i.e. the district rollup is working.
- `cities_in("Rajasthan")` ⊇ {Jaipur, Jodhpur, Udaipur, Jaisalmer}.

### Known limits (deliberate, documented)
- **Coverage is uneven.** Kolkata has 367 sights; a small town may have four. Some cities' `eat` listings carry no prices, and `meal_cost()` returns `None` rather than a guess. `coverage(city)` exposes this, and downstream agents **must** check it before committing a day to a place.
- **`intercity()` is a heuristic**, not a booking API: straight-line km × 1.3, then mode by distance (taxi <30 km, day train <300, overnight train <800, flight beyond). Verified against real routes — Delhi–Agra 233 km, Delhi–Kochi 2,699 km by air, Mumbai–Goa overnight train. Good enough to sequence days; not a fare quote.
- **The corpus is a snapshot.** Prices drift, places close. Anything time-sensitive is a `web_search` question.

---

## Phase 0 — Skeleton & Keys ✅ DONE

*Numbered 0 because it's foundational, sequenced second because the corpus was the risk worth retiring first.*

**Goal:** both providers answer, and a missing key fails before any work is done.

### Built
- `pyproject.toml` — `anthropic`, `google-genai`, `pydantic>=2`, `pytest`, `python-dotenv`. Ingestion stays stdlib-only; the corpus is reproducible from a bare Python install.
- `planner/config.py` — pinned model IDs, the FX rate (dated), and `Settings.load()`, which **raises `MissingCredentials` naming the absent key(s) and where to put them**.
- `scripts/smoke.py` — one trivial call per provider; prints resolved model ID and latency; exits non-zero on any failure.
- `.env.example` + `.gitignore` (`.env` and the page cache are never committed).
- `tests/test_config.py` — 6 tests.

### The Gemini model had to change

`gemini-2.5-pro` **404s**: it is closed to new API keys ("no longer available to new users"). The review model is now **`gemini-3.1-pro-preview`**, which is both the strongest and the fastest of the reachable Pro models.

It is **pinned, not `gemini-pro-latest`**. A floating alias lets the critic's underlying model change without a code change — and a silently-swapped critic is exactly how the broken-fixture suite (Phase 4) starts passing while nobody notices. `test_review_model_is_pinned_not_floating` enforces this, alongside a test that the critic is still a *different family* from the author — the tripwire for anyone who later "simplifies" Review onto Claude and destroys the whole point of §1.

### Exit criteria — all met
- `python scripts/smoke.py` → OK from `claude-opus-4-8`, `claude-sonnet-5`, **and** `gemini-3.1-pro-preview`; exit 0.
- Removing either key raises `MissingCredentials` naming the key and pointing at `.env` — asserted for both keys, and for both-missing-at-once. Not a `KeyError` three layers down.

---

## Phase 2 — Contracts ✅ DONE

**Goal:** the architecture.md §3 data model, validated against *both* providers' schema dialects.

### Build
- `planner/models.py` — `TripConstraints`, `Finding`, `Block`, `Transit`, `DayPlan`, `Swap`, `BudgetPlan`, `Check`, `ReviewResult`, `Itinerary`.
- India-specific fields:
  - `TripConstraints.budget_inr` — always ₹. Foreign currency converts once, at parse time, and `currency_note` records what the user actually said.
  - `TripConstraints.traveler_type: Literal["resident", "foreigner"]` — **drives which price the Budget agent reads.** Defaults to `resident`; a request in USD/EUR implies `foreigner`.
  - `TripConstraints.cities` **may be empty** — the user named a region ("Kerala") and Research must choose.
  - `Finding.lat/lon` — from the corpus. Enables real clustering.
  - `Finding.source` — required, not optional. It is the anti-hallucination gate.
- Validators that encode real constraints:
  - `BudgetPlan.total == stay + transport + food + activities` — asserted in Python, **never trusted from the LLM**.
  - `DayPlan.day` 1-indexed and unique.
  - `Itinerary.with_caveats(failed_checks)` — the honest-partial path.

### Exit criteria
- `ReviewResult.model_json_schema()` is accepted by **both** Anthropic's tool-schema path and Gemini's `response_schema` path — asserted by a test that calls each adapter's translation function, not by eyeballing.
- A `BudgetPlan` whose total disagrees with its parts raises `ValidationError`.

### Watch for
Gemini's schema dialect is narrower than Anthropic's — weaker `Literal` support, no `anyOf` on some paths. **`ReviewResult` must stay flat**: primitives, enums, lists of flat objects. Push complexity into `Itinerary` (Claude-only) where it's free.

---

## Phase 3 — LLM Adapters ✅ DONE

**Goal:** `ClaudeLLM` and `GeminiLLM` behind one protocol, each returning a validated Pydantic object.

### Build
- `llm/base.py` — the `LLM` protocol, shared `Tool` type.
- `llm/claude.py` — Pydantic → tool-shaped JSON schema → forced tool use → parse back. Handles the tool-call loop.
- `llm/gemini.py` — Pydantic → `response_schema` + `response_mime_type="application/json"` → parse back. **No tool loop** — the only Gemini agent is Review, which has no tools. Don't build what you don't need.
- Both: one retry on transient error, timeout, structured logging of tokens/latency/cost.

### Exit criteria
- Both adapters return a valid Pydantic instance for the same trivial schema.
- `ClaudeLLM` completes a two-step tool loop against a stub tool.
- A garbage response raises rather than returning a half-populated object.

### Watch for
Don't build a "unified" abstraction that pretends the providers are identical. Claude does tool use; Gemini here doesn't. `tools=None` for Gemini is fine. A leaky-but-honest interface beats a tidy one that lies.

---

## Phase 4 — Review Agent ⭐ (Gemini) ✅ DONE

**The keystone.** Everything after is graded by what you build here.

### Build
- `planner/checks.py` — **mechanical** checks, pure Python, no LLM:
  - day count == `duration_days`
  - every city in `constraints.cities` appears in some `DayPlan`
  - `budget.total <= budget_inr`
  - no day exceeds 90 min intra-city transit
  - intercity hops ≤ cities − 1
  - **every `Finding` traces to a real corpus listing** — only possible because the data is real. A hard anti-hallucination gate no LLM can talk past.
  - **every attraction is costed at the traveler's own rate** — `traveler_type == "foreigner"` ⇒ Amber Fort contributes ₹500, not ₹100.
- `prompts/review.gemini.md` — adversarial: *find what is wrong with this plan*. Pass only when every check cites `evidence`. Gemini-tuned, not portable.
- `agents/review.py` — takes `(raw_request, itinerary)`, runs mechanical checks in Python, sends `(raw_request, itinerary_json)` to Gemini for the **judgment** checks only (does this match "forts + street food"? does it genuinely avoid crowds? is the pacing realistic for Indian traffic?), merges into one `ReviewResult`.
- **Fail-closed:** Gemini error/timeout/unparseable after one retry → mechanical checks only + explicit caveat that judgment checks did not run. **Never an unqualified pass.**
- `tests/fixtures/itineraries/` — hand-written, **before the agent that would produce them**:
  - `good.json` — passes all checks
  - `too_many_days.json` — 8 days for a 7-day request
  - `missing_jodhpur.json` — two of the three cities
  - `over_budget.json` — ₹80,000 total
  - `resident_price.json` — a foreign traveller costed at Amber Fort's ₹100 instead of ₹500. **The India-specific trap.** Mechanically self-consistent; caught only by the pricing check.
  - `invented_fort.json` — a plausible-sounding fort that is not in the corpus. Caught only by the corpus check.
  - `crowded.json` — Taj Mahal at noon on a Saturday. Mechanically valid; LLM-only.
  - `wrong_theme.json` — malls and nightlife, no forts, no street food. LLM-only.

### Exit criteria
- All seven broken fixtures **rejected**, each with `revision_instructions` naming the deficient agent.
- `good.json` passes.
- `crowded.json` and `wrong_theme.json` are caught by the **LLM** checks — if mechanical checks catch them, the fixtures aren't testing what you think.
- `resident_price.json` and `invented_fort.json` are caught by the **corpus** checks.
- Network kill mid-run → mechanical-only + caveat, never a pass.

### Watch for
**Critic drift is what ends this project quietly.** A Review agent that passes everything is worse than none — it manufactures confidence. The broken-fixture suite is the tripwire: it must keep failing them. Run it on every prompt edit; treat a newly-passing bad fixture as a P0 regression, not a pleasant surprise.

---

## Phase 5 — Orchestrator: Parse ✅ DONE

**Goal:** free text → `TripConstraints`.

### Build
- `prompts/orchestrator.parse.md` — extract the constraint types. **Anything unsaid goes in `unstated`, never invented** (dates, pace, dietary needs, party size).
- India specifics:
  - Normalize city aliases against the corpus: Bombay→Mumbai, Bengaluru→Bangalore, Benares→Varanasi, Calcutta→Kolkata, Madras→Chennai. `corpus.resolve()` already does case-insensitive matching; aliases are a lookup on top.
  - **Region-only requests are valid.** "Kerala", "the Northeast", "Rajasthan" → `cities: []` plus `region` set. Do not invent cities at parse time; that is Research's job, with the corpus in hand.
  - Reject a destination not in the corpus with a useful error naming what *is* available. A loud 404 beats a hallucinated town.
  - Infer `traveler_type`: a budget in USD/EUR/GBP means the traveller is almost certainly a foreigner, and therefore pays foreigner rates. Record the inference in `unstated` — it's an assumption, and it moves the activities budget 5×.

### Exit criteria
- Canonical request parses exactly.
- "Plan a trip to India" alone → `unstated` populated, **no hallucinated budget or duration**.
- "$700 budget" → `budget_inr ≈ 61,600`, `traveler_type: "foreigner"`, and `currency_note` records the original.
- "5 days in Kerala" → `cities: []`, `region: "Kerala"`, and does **not** fail.
- An out-of-corpus destination fails loudly.

### Watch for
A mis-parse is invisible to every downstream agent — they only see `TripConstraints`. That's exactly why Review gets the **raw user string**. Test it: hand Review a correct-looking itinerary built from *wrong* constraints; confirm it catches the mismatch against the raw text.

---

## Phase 6 — Destination Research (Claude) ✅ DONE

**Goal:** `TripConstraints` → `list[Finding]`, grounded in the corpus.

### Built
- `agents/research.py` — city selection, then grounding. Tools: `find_listings` (over `corpus.find()`), `city_coverage`.
- `tools/web.py` — Claude's server-side web search, capped at **3 uses per run**. It can inform `crowd_level`, closures and timing; it **cannot source a recommendation**. A search result is not a citation.
- `prompts/research.md`, `tests/test_research.py` — 18 offline tests + 3 live.

### The gate holds by construction, not by inspection

The design decision that matters: **the model returns a *reference*, not a `Finding`.** `_Pick` is city + name + judgment (priority, crowd level, why it fits) — and nothing else. Coordinates, `source`, and the ticket price *at this traveller's own rate* are read out of the corpus listing in Python.

So a `Finding` cannot exist unless its listing does. The 100% corpus rule isn't enforced by checking the model's output; it is unrepresentable to violate it. `checks.findings_exist_in_corpus` is now a second lock on a door that is already shut — which is what you want from a gate this load-bearing. Anything that doesn't round-trip is dropped loudly: an invented "Amber Palace Fort", a city outside the trip, or an untyped `{{listing}}` (the Phase 1 consulate trap — still not somewhere to send anyone).

### The optimism trap, and why the prompt alone wasn't enough

Told "hate crowds", a model marks everything `low`, and the avoidance becomes decoration. The prompt says the Taj Mahal is `high` whatever the traveller wishes — but a prompt is a request, so the code enforces the consequence: a `crowd_level: "high"` + `must_do` pairing is **demoted to `nice_to_have`**, with the honest label left intact.

Live, Agra came back exactly right: Taj Mahal `high` and demoted, with Itimad-ud-Daulah and Sikandra promoted in its place. The traveller still gets told the Taj is there; they just aren't sent there as an unmissable.

### City selection is Python-shortlisted, model-chosen

For "5 days in Kerala", `coverage()` ranks the candidates **in code** and the model may choose only from that shortlist. Coverage is the one thing the model cannot see and the one thing that decides whether a day in a city is real. A choice that sprawls (Delhi + Chennai) is refused as a transit itinerary; thin material raises `ResearchFailed` rather than producing a plausible-looking plan built on two findings. An honest failure beats a confident fiction.

### Two things this forced on the adapter (Phase 3)

Research is the first agent that really *browses*, and it found a cap sized for a one-shot parser:

1. **`MAX_TOOL_STEPS` was 8.** Three cities × several `kind`s is legitimately a dozen searches, so the loop died mid-research and returned a thinner plan than the corpus supports — a cap that silently degrades the work instead of catching a runaway. Now 16.
2. **The final turn now forces the answer tool.** An agent still searching when its budget runs out should hand over what it has and let `_require_enough` judge it, rather than discarding a dozen good tool calls because it was one search from done.

Also: `ServerTool` — Anthropic runs web search itself, so its spec crosses the wire untranslated and the loop handles the `pause_turn` it produces.

### Exit criteria — all met
- **100% of `Finding`s resolve to a corpus listing** — by construction, and asserted live across the canonical request.
- ≥2 `must_do` and ≥3 `nice_to_have` per city, or `ResearchFailed`.
- No `Finding` is simultaneously `crowd_level: "high"` and `must_do` for someone who said they hate crowds.
- The **Taj Mahal does not come back "low"** — asserted, live. This is the tripwire on the optimism trap.
- "5 days in Kerala" yields cities that exist, have coverage, and are within reach of one another.

---

## Phase 7 — Logistics (Claude) ✅ DONE

**Goal:** `Findings` → `list[DayPlan]`. With **real coordinates**.

### Built
- `tools/geo.py` — clustering, routed distances, and city-specific traffic speeds. All arithmetic, none of it asked of a model.
- `agents/logistics.py` — the model sequences; the code computes every number and then enforces the rules the prompt asked for.
- `prompts/logistics.md`, `tests/test_logistics.py` — 16 offline tests + 1 live.

### The clustering is arithmetic, which is what makes the exit criterion assertable

The model is handed **precomputed clusters** — single-linkage over the real coordinates — and told to give each day one cluster. It does not eyeball what is near what.

That is not a stylistic preference: it is what allows "every same-day pair of findings is within a computed radius" to be a *hard check*. Had an LLM done the grouping, the check would be grading its own homework.

Single-linkage, not k-means: we don't know how many days a city gets (that's the model's call), and k-means would force sights into k groups whether or not the geography has k groups in it. Chaining is right — a string of sights along one ridge is one day's circuit, however long the string. Calibrated on the Jaipur hill forts, which are the case that must come out right: Amber→Jaigarh is 0.8 km but Jaigarh→Nahargarh is 8.3, and all three are one day. At an 8 km link, Nahargarh split off into a cluster of one — defensible on the numbers, obviously wrong to a traveller. The link is 10 km; **the 90-minute cap, not the radius, is what actually protects the day.**

### Nobody travels in a straight line

The first cut costed legs at crow-flies km, and Delhi's Qutub Minar → Red Fort came out a comfortable 15.6 km. It is ~22 km around the Ring Road. A `ROUTE_FACTOR` of 1.4 corrects it (`corpus.intercity()` already did the same at 1.3 — a dense street grid is worse than a highway, not better), and only *then* does that pair blow the transit cap, which is the correct answer.

This is the phase's central trap and it is quiet: at naive haversine ÷ 30 km/h every plan comes out optimistic, the 90-minute cap silently stops binding, and the itinerary becomes a document about traffic.

### Overnight trains, and the hop that eats its day

`Transit.overnight` is load-bearing. An overnight train costs neither a hotel night nor a day, so the arrival day keeps a full three blocks. A **daytime** hop of 5h+ *is* the day: at most one block.

Saying that in the prompt was not enough — live, the model gave a 5.8h Jodhpur→Udaipur train three sights on the arrival day. The fix was to attach the consequence **to the specific hop, in the brief where it is being read** ("this hop eats its day: plan AT MOST 1 block"), not to state the rule in the abstract. The code still enforces it either way.

### Three things the live run found that the tests didn't

Worth stating because none is visible from a passing test suite:

1. **A block is not a journey.** The model wrote a block called "Overnight train to Jodhpur". Reasonable instinct — the transit is a separate field, built in code the moment the day's city changes. The prompt now says so.
2. **Two mornings in one day.** A day with two `morning` blocks and no evening is a double-booking, not a busy morning. Now rejected, and stated in the prompt.
3. **A canonical run cost $1.16** — over Phase 10's entire per-run budget, for two agents out of four. The culprit: every tool result is re-sent with every subsequent turn, so a fat `find_listings` payload is paid for a dozen times over. Trimming the description to 160 chars and dropping the coordinates (which the model isn't allowed to use anyway — `geo.py` does the distances) brought it back down. **Watch this in Phase 9:** the revision loop multiplies it.

### Two more adapter changes (Phase 3)

Both from real live failures, both about not throwing away good work over a clerical slip:

- **One repair turn on a schema violation.** One pick in a list of nine came back without its `name`, and strict validation binned the other eight. A schema violation — unlike a bad idea — is something the model can fix if you show it the error. Two strikes and it is a real failure.
- **Stringified answers are decoded.** Claude sometimes JSON-encodes the whole object inside its own field (`{"days": "{\"days\": [...]}"}`). The content is right and the encoding is wrong; decoding beats spending a turn on it. Nothing is guessed — it either parses as the schema or it doesn't.

Research got a related fix: a pick whose `city` field held a *place* (`"city": "Jaswant Thada"`) is recovered by looking the name up across the trip's cities — but **only if it resolves to exactly one**. "Sheesh Mahal" exists in both Jaipur and Udaipur, and guessing is how a Udaipur palace lands on a Jaipur day.

### Exit criteria — all met
- Canonical request → 7 days across Jaipur/Jodhpur/Udaipur, two hops, no backtracking, with a **named overnight sleeper** Jaipur→Jodhpur.
- No day violates the 90-minute cap — enforced on computed minutes, not stated ones.
- **Clusters are verifiable:** every same-day pair of findings is within `MAX_SAME_DAY_SPREAD_KM`. Asserted, live.
- A day-eating train gets one block; the overnight one gets three.

---

## Phase 8 — Budget (Claude) ✅ DONE

**Goal:** envelope up front, real costing after the plan exists. In ₹, **at the traveller's own rate**.

### Built
- `agents/budget.py` — `envelope(constraints)` (per-category caps, pre-plan) and `cost(constraints, days)` (real totals + swaps, post-plan). `recost(itinerary)` is the same thing for a draft that already exists.
- `prompts/budget.md`, `tests/test_budget.py` — 20 offline tests + 1 live.
- `BudgetPlan.excludes` — new field. A foreigner handed a ₹60,000 plan assumes it flew them here, and the omission is invisible: every number under it is right.

### The model does not produce a single number

This is the phase where the division of labour gets sharpest. Every rupee in a `BudgetPlan` is computed in Python from a corpus listing. Claude is consulted for exactly one thing — *which* of a set of computed savings to make — and even then it may only choose from candidates that code generated and priced. An id outside that list is dropped, not costed.

That isn't fastidiousness about arithmetic; it is the only reason the exit criterion below is assertable. A foreigner's Amber Fort ticket contributes ₹500 because `listing.cost_for("foreigner")` says so, not because a model was asked and agreed.

### Costing re-reads the corpus rather than trusting the Finding

Research grounds each `Finding.est_cost_inr` from the same listing, so the two should always agree. `cost()` re-reads it anyway. If they ever disagree the corpus is right — and summing `est_cost_inr` would quietly make Budget an *amplifier* for an upstream mispricing instead of a check on it. Asserted: a Finding carrying Amber Fort's ₹100 for a foreigner is still costed at ₹500.

### A swap set that doesn't close the gap is a gesture

The model is told to pick the fewest savings that cover the overage and stop — over-saving is not thrift, it is a worse trip than the one they budgeted for. But *asking* isn't enforcing, so the code finishes what it started: the largest untaken candidates are added, in order, until the gap is closed.

Live, on a ₹14,761 plan against ₹12,000, it took exactly one swap — Jaipur mid-range hotels (₹1,899/night) → budget guesthouses (₹1,200), saving ₹2,796 against a ₹2,761 overage — and left the forts and the street food alone. Lodging first is not just where the money is, it is the saving a traveller will never remember making.

### When the trip genuinely doesn't fit, it says so

₹6,000 does not buy 5 days in Jaipur — not at the cheapest bed and the cheapest plate the corpus knows of. The swaps then report how far they get, `over_budget` stays `true`, and the revision loop is told the truth. The alternative is a fictional saving: a ₹6,000 plan that costs ₹15,000 on arrival. Same rule as the price parser — **never invent a number to make the output look complete.**

### Exit criteria — all met
- Envelope sums to ≤ `budget_inr` — including for a region-only request, where it is sized against the same coverage-ranked shortlist Research is choosing from in parallel.
- **Every attraction is costed at the traveller's own rate.** Amber Fort contributes ₹500 to a `foreigner` itinerary, ₹100 to a resident's. This test alone justifies Phase 1.
- An over-budget draft → `over_budget: true` and swaps that close the gap (`sum(saves_inr) >= overage`), asserted both stubbed and live.
- `cost()` leaves the input `Itinerary` byte-identical — asserted on the serialized JSON.
- A `must_do` is never proposed as a saving.

### Confirmed: the money is in the beds, not the tickets
The canonical shape came out right — stay ₹7,596 · food ₹4,950 · transport ₹1,665 · **activities ₹550**. If a run ever reports activities as the dominant line item, something upstream is wrong.

---

## Phase 9 — Synthesis & Revision Loop ✅ DONE

**Goal:** the pipeline closes. Draft → review → revise → ship.

### Built
- `agents/orchestrator.py::synthesize()` — the **single writer**. Research proposes places, Budget proposes swaps, and neither edits anything; this is the one function that assembles the result.
- `graph.py` — the §2 sequencing (A: Research ∥ Budget.envelope · B: Logistics · C: Budget.cost · synthesize → review → revise), `MAX_REVISIONS = 2`, and a per-attempt cost meter.
- `planner/__main__.py` — `python -m planner "<request>"`, deliberately plain (Phase 10 owns the table). What it gets right *now* is the contract at the edge: **a plan that failed review exits non-zero and says why.**
- `prompts/orchestrator.synthesize.md`, `tests/test_graph.py` — 12 tests, every agent stubbed.

### The model writes prose, and nothing else

`_Summary` has one field. Days, prices and places are already decided by the time synthesis runs, and handing them back to a model to "assemble" is handing it a chance to drop a day, round a total, or add a restaurant that exists nowhere in the corpus. The `Itinerary` is built in Python from the three agents' artifacts; the model writes the paragraph on top of it. It is the last place a hallucination could still reach the traveller, so it is the place with the least room to.

### A revision that changes nothing is a revision that costs double

Re-running Budget with the same inputs and a politely-worded complaint produces the same number, twice, at twice the price. **Feedback is what the model reads; a mode change is what makes the number move.** So a budget failure re-runs `cost(thrift=True)` — the same trip, costed at the cheaper end of the same real listings, *taking* the swaps it proposed last time. Budget's swaps stop being decorative the moment something can act on them.

Targeted re-runs are asserted on call counts, not believed on the strength of an if-statement: a budget failure leaves `research.calls == 1`.

### Three things the live runs found, none of them visible from a passing test suite

1. **A failed revision destroyed a good plan.** Research raised `ResearchFailed` on revision 2 — and the run, which was holding a complete, within-budget, 7-day itinerary from attempt 1, died with a traceback. An agent refusing to build a worse plan is doing its job; it must not take the existing plan down with it. A failed revision now keeps the plan it was trying to improve and ships it with caveats, and **the attempt is still recorded** — a revision that cost money and changed nothing is exactly what the cost log is for.
2. **Two Phase 6 rules were measuring different things, and only one knew it.** Jodhpur's headline sight is Mehrangarh Fort, which is genuinely crowded, so the crowd-demotion rule moved it to `nice_to_have` — which took Jodhpur to one `must_do`, under `MIN_MUST_DO`, and failed the *entire trip* for want of material it had actually found. The minimum asks whether the corpus **has** enough here to fill a day; the demotion says what the **traveller wants**. A sight demoted for crowds now still counts as material — still on the plan, still visited, just not sold as unmissable. This one made the canonical request fail 100% of the time.
3. **The critic earned its keep, and found a hole in Phase 7.** Gemini rejected a day that scheduled Ghanta Ghar at 09:00 in Jodhpur *on the same day as a 5.8-hour train from Udaipur*. The block cap was satisfied (one block), every number was self-consistent, and the plan was simply impossible. **Capping how much a travel day holds says nothing about when it holds it** — the one block a day-eating hop allows must now be an evening block, in code and in the brief. This is precisely the class of error a cross-family critic is for: mechanically flawless, obviously wrong to a human.

### Exit criteria — all met
- A budget failure is caught by Review and **fixed on revision 1** (`thrift` re-costing), asserted end to end against stubbed agents.
- Unfixable-in-2 ships with `caveats` naming every failed check, and exits non-zero. Never a silent pass.
- **A budget-only failure does not re-run Research** — asserted on call counts.
- Phase A concurrency is real — asserted on wall clock against two 0.3 s agents.
- A dead reviewer (`judgment_checks_ran`) triggers **no** revision: no re-run fixes a dead Gemini, and spending a full pipeline to prove it is the waste this loop exists to avoid.

### Cost control (landed after Phase 9, ahead of Phase 10's regressions)

Two changes, both offline-verifiable, both prerequisites for anything else — including for running on a free tier, whose daily limits are measured in **tokens**, not dollars.

**1. Prompt caching on the tool loop.** The cost problem is structural, not careless: **a tool loop re-sends its entire history on every turn**, so a fat `find_listings` payload from turn 2 is paid for again on turns 3…16. Research legitimately makes ~35 tool calls — that is how one agent reached ~280k input tokens. Phase 7 attacked the *size* of those payloads (trimming descriptions, dropping coordinates); this attacks the **repetition**, which is the part that multiplies.

Caching is a prefix match, and the prefix renders `tools → system → messages`. So:

- A breakpoint on the **system block** caches the system prompt *and* the tool schemas together — the biggest fixed thing re-sent every turn.
- A **rolling breakpoint** sits on the newest tool result, so turn N reads everything turns 1…N-1 wrote. It *moves* rather than accumulates: a request may carry at most **4** breakpoints, and a 16-step loop would blow that on turn 5.

A cache read costs **0.1×** an input token and a write **1.25×** — two calls against one prefix already pay for themselves, and a tool loop makes sixteen. `Usage` now tracks cached tokens separately and exposes `cache_hit_rate`, because a run reporting 300k input tokens and one reporting 300k *cached* tokens differ by ~10× in cost and by nothing else. **A hit rate near zero is the tripwire for a silent invalidator** — anything that makes the prefix differ per turn.

**2. A hard cost ceiling.** `MAX_RUN_COST_USD = 1.50`, checked **before** each revision — the only moment at which stopping still saves anything, since a revision costs what the agents it re-runs cost. Tripping it is not an error: the plan ships with a failed `revision_budget` check saying it was cut short. A run that quietly stopped revising looks exactly like one that had nothing left to fix, and the plan ships either way — so **the only thing distinguishing them is whether we said so.** This would also have caught the two runs that died mid-flight *after* Research had done its expensive work and bought nothing.

Both are asserted offline (`test_llm.py`, `test_graph.py`). The hit rate itself cannot be — a stub has nothing to cache — so it was confirmed with one live Research run:

| Canonical Research (16 turns, 35 tool calls, 17 findings) | |
|---|---|
| Fresh input tokens | 692 |
| Cache **writes** (1.25×) | 21,945 |
| Cache **reads** (0.1×) | 231,294 |
| **Hit rate** | **91%** |
| Cost | **$0.23** (was **$0.84** uncached) |

Same 17 findings, same tool calls, **3.6× cheaper** — on the agent that was ~80% of the run's spend. The 91% is the proof there is no silent invalidator: essentially the entire prompt is being served from cache from turn 2 onward.

Phase 10's `< $1/run` target now looks reachable rather than aspirational: the pre-caching canonical run was $2.25, and Research appears in it up to three times.

### Honesty about coverage — the failure a revision cannot fix

The canonical run failed `matches_stated_interests`, and **Gemini was right**: street food is genuinely absent from Udaipur's and Jodhpur's corpus listings, so Research picked a sit-down thali hall because there was little else. The loop then re-ran Research against material that does not exist, at ~$0.23 a go, to arrive at the same plan. That single failure is most of the difference between a $0.45 run and a $2.25 one.

**A coverage limit is not a planning error. No revision fixes one.** Two changes:

**1. `research.coverage_gaps()` — pure Python, before any model runs.** A stated preference the corpus cannot serve becomes a `caveat` on the itinerary and a section in the synthesis brief, so the traveller is *told* — up front, in the summary they read — rather than quietly handed a lesser trip. On the canonical request it reports exactly what Gemini did: street food, Udaipur (0) and Jodhpur (0), and **not** Jaipur, which really does take you for kachori and lassi.

Two traps, both hit:
- **`corpus.find()` was the wrong tool.** It ranks on *any* unstemmed term, so `"forts"` never matched `"Mehrangarh **Fort**"` and the first cut reported that **Jodhpur has no forts** — about the most wrong a statement about Jodhpur can be. A gap check that invents gaps is worse than none: it would put a false caveat on a plan built around the very thing it claims is missing. Now: stem the terms, and require *all* of them.
- **The corpus does not speak in preferences.** It writes "kachori", "chaat", "lassi" — never "street food". So a *low* count is weak evidence, and only a *zero* count is strong. The threshold sits at near-absence deliberately: a caveat on every plan is a caveat nobody reads.

**2. A revision must make progress.** If an agent was already re-run to fix a check and that check failed again, it does not get re-run a third time — re-running it is *proven* not to work, and the loop stops and ships the caveat. This is general, not a special case for coverage: it is the rule that a revision has to earn its cost.

### The canonical run, end to end — and what it says about Phase 10

The pipeline closes. It also **did not pass**, and shipped saying so:

```
attempt 0 (initial draft):              failed respects_avoidances, realistic_pacing, internally_coherent — 1086s, $0.90
attempt 1 (logistics, research, synth): failed realistic_pacing, internally_coherent                      —  182s, $1.26
attempt 2 (logistics, synthesis):       failed matches_stated_interests, realistic_pacing, …              —   82s, $0.09
run: SHIPPED WITH CAVEATS in 1351s, 2 revisions, $2.25 — exit 1
```

That is the honest-partial path working exactly as designed, and the summary it wrote is genuinely candid ("Day 3 is thin… the eating is thinner than your love of street food deserves… seven listings carry no price, treat them as unknowns rather than free"). But it is **nowhere near Phase 10's exit criteria — < 3 min, < $1** — and it is failing real checks. Three problems, all Phase 10's:

1. **Cost and latency are 2× and 7× over.** Attempt 1 alone cost $1.26 because it re-ran Research whole (~35 tool calls, ~280k input tokens) to fix a judgment check. **This is the loop rebuilding instead of patching** — the exact failure predicted above. `revision_instructions` need to be actionable enough to patch a plan, and Research's tool-result payload needs to stop being re-sent a dozen times over.
2. **Attempt 0 took 1086 s.** Almost all of it Research, most of that web search. The 3-search cap is not a latency cap.
3. **The judgment checks are failing for a real reason, and the loop cannot fix it.** "Street food is missing in Udaipur and Jodhpur" is *true* — the corpus's `eat` listings for those cities are thin, and Research picked a sit-down thali hall because there was little else. That is a coverage problem being surfaced honestly by the critic, and the right answer may be to say so to the traveller rather than to keep re-running Research against material that isn't there.

---

## Phase 10 — End-to-End & Polish

### Build
- `tests/test_e2e.py` — the canonical Rajasthan request against all six checks.
- CLI output: day-by-day, lodging areas, train legs, budget table in ₹, caveats, and — for a `foreigner` traveller — an explicit **"excludes international airfare"** line.
- `--verbose`: per-agent timings, tokens, cost, review checks with evidence. For a multi-agent demo the *coordination* is the product — make it visible.
- Regression requests, each testing something the canonical one doesn't:
  - **"5 days in Kerala on ₹40,000, backwaters and no temples"** — region-only; the planner must choose the cities. *Also tests preferences pointed **away** from temples: the prompts must not assume every Indian trip is temples.*
  - **"Golden Triangle, 7 days, $2,000, history and street food"** — 3 cities, alias expansion (Delhi + Agra + Jaipur), and a **USD budget ⇒ foreigner rates** end-to-end.
  - **"Solo female traveller, Varanasi + Rishikesh, 6 days, ₹35,000, spiritual sites, avoid touts"** — tests Stay safe content and a tight budget.
  - **"10 days Himalayan North, budget backpacking"** — thin-coverage region; the planner must lean on `coverage()` and degrade honestly rather than invent.

### Exit criteria
- `python -m planner "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. Love forts and street food, hate crowds."` → complete itinerary passing all six checks.
- All four regressions produce plausible plans **or fail loudly with reasons** — an honest failure counts.
- Run: < 3 min, < $1 API spend.
- Fresh clone + 2 keys + `pip install -e .` + `python scripts/crawl_india.py` → working run, no undocumented steps.

---

## Cross-cutting metrics

| Metric | Where | Why |
|---|---|---|
| Findings resolving to corpus listings | `checks.py` | Must be 100%. The anti-hallucination gate |
| Attractions costed at the traveller's own rate | `checks.py` | A foreigner-rate miss understates activities 5× and nothing else catches it |
| Review pass rate on broken fixtures | `test_review.py` | **The tripwire.** Must stay at 100% rejected |
| Tokens + cost per agent per run | adapter logs | Revision loops are the runaway risk |
| Revisions per run | `graph.py` | Rising = an upstream agent is degrading |
| Corpus coverage of the chosen cities | `agents/research.py` | Planning a day in a city we know six things about is how this becomes fiction |

## Definition of done

The system takes a free-text request for **anywhere in India** — a named city list or just a region — and returns a plan that passes its own critic, where the critic is a different model family, sees the raw request, cites evidence, provably rejects seven hand-broken itineraries, and where **every recommendation traces to a real Wikivoyage listing at the price that particular traveller actually pays.**

Not "it produced an itinerary." An itinerary is easy. A *checked, grounded* itinerary is the product.
