# Edge Cases

Companion to [implementationplan.md](implementationplan.md). That file says what to build
and in what order; this one is the list of things that **will** go wrong, what happens
when they do, and which test proves it.

Two rules govern every entry:

1. **A missing answer is recoverable; an invented one is not.** Where the data is absent
   or ambiguous, return `None` and say so. Never guess a number — a guessed price is
   indistinguishable from a real one at every layer above it.
2. **Degrade the claim, never the standard.** When a component fails, the output says it
   failed. Nothing in this system is allowed to get quieter as it gets less reliable.

Status key: **✅ handled + tested** · **⚠️ known, unhandled** · **🔭 anticipated (phase not built)**

---

## 1. The corpus is real data, so it is dirty

Wikivoyage is written by humans. Every assumption you'd like to make about it is false
somewhere in the 19,820 listings.

| # | Edge case | What breaks | Status |
|---|---|---|---|
| 1.1 | **Dual pricing.** Amber Fort is ₹100 for an Indian, ₹500 for a foreigner. Wikivoyage writes the pair in every possible order. | Take the first number and a foreign traveller's activity budget is understated 5×. **Nothing downstream catches it** — every figure stays self-consistent. | ✅ `parse_price_inr(traveler=…)`; `resident_price.json` |
| 1.2 | **Ambiguous price strings** — `"varies"`, `"free with fort ticket"`, `"₹100 per person per hour"`. | A regex that always returns a number will confidently return a wrong one. | ✅ returns `None`, keeps the raw string |
| 1.3 | **The source contradicts itself** — `"₹15,000-22,000, ₹400-525 for foreigners"` (the second figure is plainly USD mis-tagged). | Either reading is defensible; one of them strands a traveller. | ✅ charge the **higher**; under-costing is the direction that breaks a trip |
| 1.4 | **Corrupt coordinates.** 3 of 9,801 geocoded listings are not in India: `The Ummed Jodhpur Palace Resort` has `lon=118178.0`; **`Royal Inn Manali` has lat/lon swapped** (`77.18, 32.22`); `Rabindra Kanan` sits in the Bay of Bengal. | A swapped pair is the dangerous one — it is a *valid* coordinate, so it passes range checks and lands the listing 4,000 km away, silently wrecking any day-cluster it touches. `Finding` rejects the out-of-range one, but **not the swapped one.** | ⚠️ see below |
| 1.5 | **Coverage is wildly uneven.** Kolkata has 367 sights; a small town has four. | Committing a day to a town the corpus knows six things about is how an itinerary becomes fiction. | ✅ `coverage()` exists · 🔭 Research must *check* it (Phase 6) |
| 1.6 | **A city with no prices at all.** `meal_cost("Agra")` is `None` today. | The tempting fix is a default. A default is a fabricated number in a budget the user will act on. | ✅ returns `None` · 🔭 Budget must report it in `missing_prices`, not fill it (Phase 8) |
| 1.7 | **Untyped `{{listing}}`** is used for consulates, hospitals and offices — "United States" was once Mumbai's #1 sight. | Garbage ranks as a top attraction. | ✅ untyped ⇒ `other`, never `see` |
| 1.8 | **The crawl walks out of India** via prose links ("ruins that rival Angkor"). | Bangkok, Bali and Monaco entered the corpus on the first run. A blocklist cannot fix this — you cannot enumerate everywhere a wiki might link. | ✅ `{{IsPartOf}}` breadcrumb must climb to India |
| 1.9 | **Big cities look empty** — Delhi's own page has 31 POIs; the food and hotels live on `Delhi/Paharganj`. | A city-level crawl finds almost nothing in exactly the cities users ask for most. | ✅ district rollup (Delhi: 31 → 222 sights) |
| 1.10 | **The corpus is a snapshot.** Prices drift, places close, festivals move. | A confidently-stated closure time that is a year stale. | ✅ documented · 🔭 anything time-sensitive is a `web_search` question (Phase 6) |

### 1.4 in detail — the swapped-coordinate hole

This is the one live gap in the ingestion layer. `Finding.lat/lon` have range validators,
so `lon=118178` is rejected loudly. But `(77.18, 32.22)` is a perfectly well-formed
coordinate — it is simply in the wrong order, placing a Manali hotel in the Arabian Sea.
Range validation cannot see it.

The fix is a **bounding-box check against India** (roughly lat 6–37, lon 68–98) at corpus
load, with a swap-and-retry: if `(lon, lat)` is in India and `(lat, lon)` is not, the pair
was transposed. Cheap, and it converts a silent geographic error into a corrected point or
a dropped one. **Not yet implemented** — it belongs with Phase 7, where coordinates start
driving day clustering and a 4,000 km outlier would blow up a cluster radius.

---

## 2. The request

| # | Edge case | Expected behaviour | Status |
|---|---|---|---|
| 2.1 | **Region-only** — "5 days in Kerala" names no city. | Valid. `cities: []` + `region` set; Research chooses, with `coverage()` in hand. Do **not** invent cities at parse time. | ✅ contract allows it · 🔭 Phase 5/6 |
| 2.2 | **Nothing but a destination** — "Plan a trip to India". | `unstated` fills up. **No hallucinated budget or duration.** | 🔭 Phase 5 |
| 2.3 | **Foreign currency** — "$700 budget". | Convert once at parse time (₹88/USD, dated), record the original in `currency_note`, **and infer `traveler_type: foreigner`** — which moves the activities budget ~5×. Record the inference in `unstated`; it is an assumption, not a fact. | ✅ contract · 🔭 Phase 5 |
| 2.4 | **City aliases** — Bombay, Bengaluru, Benares, Calcutta, Madras. | Resolve against the corpus. | 🔭 Phase 5 |
| 2.5 | **Out-of-corpus destination** — "Plan 5 days in Wakanda". | Fail **loudly**, naming what *is* available. A hallucinated town is the worst possible output. | 🔭 Phase 5 |
| 2.6 | **Contradictory constraints** — "hate crowds" + "love street food". India's best street food is in packed markets. These cannot both be satisfied absolutely. | Minimize, disclose, and say it is a trade-off. See §4.2 — this one nearly broke the critic. | ✅ prompt encodes it |
| 2.7 | **Impossible budget** — "10 days across 5 cities on ₹5,000". | Fail honestly with the real numbers. Do not quietly plan a trip nobody can take. | 🔭 Phase 8 |
| 2.8 | **A mis-parse is invisible downstream.** Every agent sees only `TripConstraints`; if the parse dropped "no temples", nothing below it can ever know. | This is why **Review gets the raw user string**, not the parsed constraints. It is the only component that can catch it. | ✅ by design |

---

## 3. Providers

| # | Edge case | Expected behaviour | Status |
|---|---|---|---|
| 3.1 | **Missing API key.** | `MissingCredentials` at startup, naming the key — not a `KeyError` three layers down, and never after a full Claude pipeline has been paid for. | ✅ |
| 3.2 | **Gemini's schema dialect is narrower than Anthropic's** — no `$ref`, no `$defs`, no `anyOf`, no `const`. | `ReviewResult` stays flat; the translator inlines refs and collapses `str \| None` into `nullable`. A genuine union **raises at translation**, offline, rather than 400-ing after the plan is built. | ✅ |
| 3.3 | **Model returns prose instead of calling the tool.** | Nudge once, then fail after `MAX_TOOL_STEPS`. Never return a half-populated object. | ✅ |
| 3.4 | **A tool raises** (bad argument, unknown city). | Reported *back to the model* as `is_error` — it can fix that next turn — not thrown up the stack. | ✅ |
| 3.5 | **Garbage / truncated / safety-blocked response.** | Raise. An empty Gemini response must never read as "no problems found". | ✅ |
| 3.6 | **Transient 5xx / 429 / timeout.** | One retry. A 400 is **not** retried — it fails identically the second time and doubles the latency of a bug. | ✅ |
| 3.7 | **Floating model alias.** `gemini-pro-latest` would let the critic's model change with no code change — and a silently-swapped critic is how a broken-fixture suite starts passing. | Pinned, and a test enforces both the pin and that the critic is a *different family* from the author. | ✅ |

### 3.8 Gemini's quota is a design constraint, not an error path

**5 requests/minute · 250,000 tokens/minute · 20 requests/day.**

The daily cap is the binding one. A planning run spends up to 1 + `MAX_REVISIONS` = **3**
review calls, so the whole day is about **six runs**.

| Case | Behaviour | Status |
|---|---|---|
| RPM/TPM exceeded | **Block** and proceed. Waiting 12s is fine; a 429 that kills a run is not. | ✅ |
| RPD exceeded | **`QuotaExhausted`** — not retryable, tomorrow is not an option mid-run. Routes to the fail-closed path (§4.1), never to "skip review and pass". | ✅ |
| Two runs the same afternoon | They share the 20. The counter is persisted, because the quota belongs to the API key and the calendar day, not to a process. | ✅ |
| **A test suite that spends the real quota** | Hit for real: the offline tests drove a *fake* client but still incremented the live counter, and burned the day's budget on requests that never happened. Offline tests now inject their own quota with no state file. | ✅ (fixed) |
| A corrupt counter file | Read as zero. A bookkeeping artifact must never brick the planner. | ✅ |

**Consequence for testing:** the broken-fixture suite spends live calls only on the two
fixtures that genuinely require judgment. A suite that burned 20 requests is a suite
nobody runs twice — and this one has to run on **every prompt edit**.

---

## 4. The critic — where this project fails quietly

### 4.1 Fail-closed is the invariant

Gemini erroring, timing out, returning unparseable JSON, or running out of quota must
**never** produce an unqualified pass. It produces the mechanical checks plus an explicit,
visible caveat that the judgment checks did not run.

A critic that goes silent when it breaks is worse than no critic: it manufactures
confidence. Related, and equally load-bearing: **a judgment check the model simply didn't
return is recorded as failed**, not as passed. The fail-open reading of a missing check is
how a critic quietly stops criticising. ✅ both tested.

### 4.2 The unsatisfiable critic

**Found the hard way, and the most interesting failure in the project so far.**

The prompt originally treated an avoidance as an absolute veto. Given "love street food,
hate crowds", the critic rejected *every* plan containing street food — correctly, on its
own terms, since Rawat Mishthan Bhandar and Jodhpur's clock-tower market genuinely are
mobbed. But the two constraints came from the same sentence of the same user.

An unsatisfiable critic rejects every plan. In the Phase 9 revision loop that means: two
revisions, both rejected, ship-with-caveats — **every single time**. It is functionally
identical to having no critic, except that it also costs three Gemini calls and all your
tokens.

The fix is not to weaken the critic. It is to state what "respecting an avoidance" means:
take the quietest hour available, prefer the secondary site to the headline one, keep the
unavoidable exposure short, **label it honestly, and say out loud that it is a trade-off**.
Fail dishonesty and laziness; do not fail a plan for containing the thing the user asked
for. ✅ encoded in `prompts/review.gemini.md`.

**And the trap inside the fix:** that leniency, written loosely, leaked into
`matches_stated_interests` — and `wrong_theme.json` (bars and a cinema for someone who
asked for forts and street food) started **passing**. Caught by the fixture suite within
one run. The leniency is now explicitly scoped to `respects_avoidances` alone.

This is the single best argument for the whole broken-fixture apparatus: a prompt edit that
fixed one thing silently destroyed another, and only the tripwire noticed.

### 4.3 Critic drift

A Review agent that passes everything is the failure mode that ends this project quietly.
The broken-fixture suite is the tripwire: **all seven must keep failing.** A newly-passing
bad fixture is a P0 regression, not a pleasant surprise. Run it on every prompt edit. ✅

### 4.4 An over-strict critic is also a failure

The mirror image, and currently **⚠️ open**: the critic rejects `good.json` on genuinely
correct but increasingly fine-grained coherence points (a block note saying "11:30" inside
an `afternoon` slot). Every rejection so far has been *right* — but a critic this strict on
a hand-written good plan will push Phase 9 into revisions on plans that are fine, and each
revision costs 3 of the day's 20 Gemini calls. Tune against **agent-generated** itineraries
in Phase 9, not by hand-fitting a fixture.

---

## 5. Planning logic

| # | Edge case | Expected behaviour | Status |
|---|---|---|---|
| 5.1 | **The optimism trap.** Models label everything `crowd_level: low` because low is what you asked for. | Spot-check against reality: if the **Taj Mahal** comes back "low", the prompt is being agreeable rather than useful, and "hate crowds" is now decorative. | 🔭 Phase 6 |
| 5.2 | **Indian traffic is not European.** Delhi is 1,484 km²; 8 km can be 45 minutes. | Naive haversine ÷ 30 km/h makes every plan optimistic and the 90-minute cap meaningless. Use city-specific speeds. | 🔭 Phase 7 |
| 5.3 | **An overnight train is a feature** — it saves a hotel night *and* a travel day — but it does not consume the day it arrives on. | Caught live by the critic: an overnight train on day 4 cannot precede day-4 afternoon sightseeing in the destination. It departs the *night of day 3*. `Transit.overnight` is load-bearing. | ✅ contract enforces `overnight_train ⇒ overnight=True` |
| 5.4 | **A >800 km hop should fly**, not eat 20 hours of a 7-day trip. | Encoded in the Logistics prompt. | 🔭 Phase 7 |
| 5.5 | **`intercity()` is a heuristic**, not a booking API — straight-line km × 1.3, mode by distance. | Good enough to sequence days; **not a fare quote**, and must never be presented as one. | ✅ documented |
| 5.6 | **Where the money actually goes in India is hotels and transport**, not attractions — ₹500–1,500/day of sights against a ₹8,800 median night in Mumbai. | If Budget reports activities as the dominant line item, something is wrong. | 🔭 Phase 8 |
| 5.7 | **International airfare.** | For a `foreigner`, state explicitly that it is **excluded** — or the user assumes ₹60,000 covers their flight. | 🔭 Phase 10 |
| 5.8 | **LLM arithmetic.** | Never trusted. `BudgetPlan` refuses to construct if `total ≠ stay + transport + food + activities`. | ✅ |
| 5.9 | **Budget mutating the itinerary.** | It doesn't. Swaps are *proposals*; the Orchestrator is the single writer. `cost()` leaves its input byte-identical. | ✅ contract · 🔭 asserted in Phase 8 |
| 5.10 | **Fuzzy corpus matching** would bless "Amber Palace Fort" as if it were Amber Fort — laundering a hallucination through the anti-hallucination gate. | `corpus.listing()` is case/whitespace-insensitive but otherwise **exact**. | ✅ |

---

## 6. The loop

| # | Edge case | Expected behaviour | Status |
|---|---|---|---|
| 6.1 | **Unfixable in 2 revisions.** | Ship `with_caveats(failed_checks)`, printed and visible, **non-zero exit**. Honest partial > silent failure. | ✅ contract · 🔭 Phase 9 |
| 6.2 | **Vague `revision_instructions`** cause the Orchestrator to rebuild from scratch instead of patching — expensive, and usually worse. | Instructions **name the deficient agent**. A budget-only failure re-runs Budget + synthesis, not Research — asserted by call counts, not vibes. | ✅ `_OWNER` map · 🔭 Phase 9 |
| 6.3 | **Cost runaway.** If revision 2 costs more than the initial plan, the instructions are too vague. | Tokens logged per attempt, per agent, from Phase 3 on. | ✅ `Usage` |
| 6.4 | **A revision loop that never terminates** because the critic is unsatisfiable (§4.2). | `MAX_REVISIONS = 2` bounds it structurally — but the caveat path firing on *every* run is the symptom to watch for. | ⚠️ watch |

---

## Open items, ranked

1. **⚠️ Swapped lat/lon (§1.4).** A silent 4,000 km error that range checks cannot see. Fix with a bounding-box + transpose check before Phase 7 makes coordinates load-bearing.
2. **⚠️ `good.json` vs. an over-strict critic (§4.4).** Resolve against real agent output in Phase 9, not by hand-fitting.
3. **⚠️ Caveat path as the common case (§6.4).** If Phase 9 ships caveats on most runs, the critic is miscalibrated — not the planner.
