"""Configuration and credentials. Fails fast, at import, when a key is missing.

The planner spans two providers on purpose (architecture.md §1): Claude authors the
itinerary, Gemini reviews it. Discovering a missing GOOGLE_API_KEY only when the
Review agent runs would mean burning a full Claude pipeline first — so both keys are
checked before any agent starts.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

load_dotenv(ROOT / ".env")

# Models. Both the Orchestrator and Workers use Sonnet — planning, research,
# logistics and budget are all bounded tasks that Sonnet handles well.
# Review is Gemini — a different family, so it doesn't share Claude's
# blind spots (architecture.md §1).
ORCHESTRATOR_MODEL = "claude-sonnet-5"
WORKER_MODEL = "claude-sonnet-5"
# Pinned, not `gemini-pro-latest`. A floating alias means the critic can change
# model underneath us without a code change — and a silently-swapped critic is how
# the broken-fixture suite starts passing (architecture.md §8, "critic drift").
# `gemini-2.5-pro` is closed to new API keys and 404s; 3.1-pro-preview is current.
REVIEW_MODEL = "gemini-3.1-pro-preview"

# Gemini's quota, as issued for this key. The daily cap is the binding one: a planning
# run spends up to 1 + MAX_REVISIONS = 3 review calls, so 20/day is ~6 full runs.
# Exceeding it is not an error to retry — it routes to the fail-closed path in
# agents/review.py (mechanical checks + an explicit caveat), never to a silent pass.
GEMINI_RPM = 5
GEMINI_TPM = 250_000
GEMINI_RPD = 20
GEMINI_QUOTA_STATE = ROOT / "data" / ".gemini_quota.json"

# Trip planning doesn't need live FX; pin the rate and date it.
USD_TO_INR = 88.0
FX_RATE_DATE = "2026-07-12"

MAX_REVISIONS = 2

# The hard ceiling on a single planning run, in USD. Phase 10's target is < $1; this sits
# above it so a normal run never trips it, and far enough below a runaway that it stops one.
#
# It exists because the revision loop is the runaway risk (§9) and *it already ran away*: a
# canonical run with two revisions cost $2.25 before prompt caching landed. Two of those runs
# also died mid-flight after Research had done its expensive work, buying nothing. A ceiling
# turns "the loop is expensive" from something you discover on the invoice into something the
# run tells you, while it is still cheap to stop.
#
# Tripping it is not an error: the plan ships with a caveat saying it was cut short. An
# honest partial beats a silent bill.
MAX_RUN_COST_USD = 1.50


class MissingCredentials(RuntimeError):
    """Raised at startup when an API key is absent — never mid-run."""


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str
    google_api_key: str

    @classmethod
    def load(cls) -> "Settings":
        missing = [
            name
            for name in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY")
            if not os.environ.get(name)
        ]
        if missing:
            raise MissingCredentials(
                f"Missing required API key(s): {', '.join(missing)}.\n"
                f"Add them to {ROOT / '.env'} (see .env.example), or export them.\n"
                "Both are required: Claude writes the itinerary, Gemini reviews it."
            )
        return cls(
            anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
            google_api_key=os.environ["GOOGLE_API_KEY"],
        )
