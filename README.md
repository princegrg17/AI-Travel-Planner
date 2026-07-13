# BharatAI Luxury Travel Planner

An AI-powered travel agent that plans highly detailed, luxury trips across India. The system uses a multi-agent architecture grounded in real Wikivoyage data to curate custom itineraries, handling logistics, budget tracking, and real-time reviews.

## Architecture

The project features a **multi-agent pipeline**:
1. **Parser (Sonnet)**: Extracts user intent (destinations, duration, constraints).
2. **Researcher (Sonnet)**: Queries the offline Wikivoyage corpus for authentic listings and sightseeing spots.
3. **Logistics Engine (Sonnet + Python)**: Sequences the days and computes real geographic distances between points.
4. **Budget Allocator**: Ensures the trip strictly fits within the user's defined budget.
5. **Synthesizer (Sonnet)**: Drafts the final readable summary.
6. **Critic (Gemini)**: Acts as an independent reviewer from a different model family to verify the generated plan against hard constraints (pacing, budget, crowds, user intent).

## Tech Stack
* **Backend**: Python 3, FastAPI, pytest (201 offline tests)
* **Frontend**: React, TypeScript, Vite, Tailwind CSS v4
* **AI Models**: Claude 3.5 Sonnet (Planning), Gemini 3.1 Pro (Critic)
* **Data Source**: Offline Wikivoyage Corpus (Ground truth)

## Running Locally

1. **Backend API**
   ```bash
   pip install -e ".[web,dev]"
   python -m planner.web
   ```

2. **Frontend UI**
   ```bash
   cd web
   npm install
   npm run dev
   ```

## Development
To run the full suite of backend tests:
```bash
python -m pytest tests/ -m "not live"
```
