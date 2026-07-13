# Context — AI Travel Planner for India (Multi-Agent System)

## Purpose
Turn a short, natural-language travel request into a usable trip plan **anywhere in India**, by coordinating several specialized AI agents. The goal is to demonstrate multi-agent collaboration on a problem anyone can understand — not to ship a production travel product.

## Scope: all of India
The planner covers the whole country, not a fixed pair of cities. Its destination knowledge comes from **Wikivoyage's India tree** ([en.wikivoyage.org/wiki/India](https://en.wikivoyage.org/wiki/India), CC BY-SA), crawled once into a local corpus:

| Level | Examples |
|---|---|
| Regions (8) | Himalayan North, The Plains, Western India, Central India, Eastern India, North-Eastern India, Southern India, (+ islands) |
| States / UTs | Rajasthan, Kerala, Himachal Pradesh, Goa, Tamil Nadu, … |
| Cities | Delhi, Mumbai, Jaipur, Varanasi, Kolkata, Bangalore, Chennai, Hyderabad, Shimla, … |
| Other destinations | Taj Mahal (Agra), Hampi, Khajuraho, Ellora & Ajanta, Golden Temple, Konark, Bodh Gaya, Meenakshi Temple |
| POIs | Every `{{see}} {{do}} {{eat}} {{drink}} {{buy}} {{sleep}}` listing on every city page — geocoded, priced, described |

Any city or region in that tree is a valid destination. The planner is not hard-coded to a single itinerary shape.

## Canonical Example Request
> "Plan a 7-day trip to Rajasthan. Jaipur + Udaipur + Jodhpur. ₹60,000 budget. Love forts and street food, hate crowds."

Parsed constraints:

| Field | Value |
|---|---|
| Destination | India → Rajasthan |
| Duration | 7 days |
| Cities | Jaipur, Udaipur, Jodhpur |
| Budget | ₹60,000 (INR; USD/EUR requests are converted) |
| Preferences | Forts, street food |
| Avoidances | Crowds |

The system must handle equally well: *"5 days in Kerala on ₹40,000, backwaters and no temples"*, *"10 days Himalayan North, budget backpacking"*, or *"long weekend from Delhi, somewhere quiet"* — where the cities are not even named and the planner must choose them.

## Expected Output
- A day-by-day trip outline
- Suggested neighbourhoods / areas to stay
- Travel logistics between cities (train, bus, domestic flight)
- Budget-friendly recommendations in ₹
- A final itinerary that respects the stated preferences and constraints

## Agents

### 1. Orchestrator Agent
Owns the master plan. Reads the request, extracts constraints (destination, duration, cities, budget, preferences, avoidances), delegates work, and synthesizes the outputs into one final itinerary. When the user names a region but not cities ("Kerala", "the Northeast"), the Orchestrator asks Research to *select* the cities from the Wikivoyage tree rather than inventing them.

### 2. Destination Research Agent
Finds places, experiences, and food ideas that match the traveler's taste. Its primary source is the **local Wikivoyage corpus** (`data/india/`), with web search as a secondary check for anything time-sensitive. Recommends neighbourhoods, forts, temples, ghats, beaches, food streets, and local experiences; favours less-crowded options; separates "must-do" from "nice-to-have."

Example output: quiet stepwells near Jodhpur, street-food lanes in Old Delhi, an off-peak slot for the Taj.

### 3. Logistics Agent
Handles movement and lodging. Uses the corpus's `{{sleep}}` listings plus an intercity transit table (rail/road/air) built for India. Suggests where to stay in each city, estimates travel times, sequences days to reduce backtracking, and picks the sane mode for each hop — sleeper train for Delhi→Varanasi, flight for Delhi→Kochi, taxi for Jaipur→Ajmer.

Example output: 3 nights Jaipur, 2 nights Jodhpur, 2 nights Udaipur; overnight train Jaipur→Jodhpur.

### 4. Budget Agent
Keeps the plan affordable **in rupees**. Prices come from the corpus's `price=` fields (real Wikivoyage figures, e.g. "₹50–100 for snacks") plus per-city cost bands. Splits the budget into Stay / Transport / Food / Activities, flags overruns, and proposes cheaper alternatives. Foreign-currency budgets are converted to INR up front.

Example output: estimated total ₹52,400; heritage haveli in central Udaipur too expensive → suggest a guesthouse near Chandpole.

### 5. Review Agent
Validates the itinerary before it reaches the user. Checks that it:
- Fits the requested number of days
- Includes every city the user named (and only sensible ones if they named none)
- Stays within the stated budget, in the stated currency
- Aligns with the stated preferences ("forts + street food")
- Avoids what the user said they dislike (crowds)
- Is realistic given real Indian travel times — no 600 km day trips by road

## Flow
1. User submits a free-text request.
2. Orchestrator extracts constraints and delegates.
3. Destination Research, Logistics, and Budget agents produce their pieces, grounded in the Wikivoyage corpus.
4. Orchestrator synthesizes a draft itinerary.
5. Review Agent validates; failures loop back for revision.
6. Final itinerary is returned to the user.

## Non-Goals
- Real bookings, payments, or live inventory
- Perfect pricing accuracy — Wikivoyage figures and estimated bands are acceptable
- Destinations outside India
- Live train/flight availability (the transit table is representative, not a booking API)

## Attribution
Destination data is derived from Wikivoyage and is licensed **CC BY-SA 4.0**. Any surfaced recommendation carries a `source` URL back to the originating Wikivoyage page.
