"""Web search — for the things a crawl cannot know.

The corpus is a snapshot: it has coordinates, prices and hours, and it has them
offline and deterministically. What it does not have is *now*. A fort closed for
restoration, a festival that fills a city the week the traveller arrives, whether the
Taj Mahal is actually bearable on a Saturday — none of that is in a Wikivoyage dump,
and all of it changes the plan.

Two rules keep this from undermining Phase 1:

1. **Search never sources a `Finding`.** Every recommendation still traces to a corpus
   listing (`checks.findings_exist_in_corpus`). Search informs `crowd_level`, timing and
   avoidances — it does not add places. A search result is not a citation.
2. **It is capped.** `MAX_SEARCHES_PER_RUN` bounds latency and spend, and the cap is the
   point: an agent given unlimited search will browse instead of plan.

Anthropic runs this one itself, so there is no Python `run` here — just the spec.
"""

from __future__ import annotations

from planner.llm.base import ServerTool

#: Anthropic's server-side web search tool, pinned like every other model-facing ID.
WEB_SEARCH_TOOL = "web_search_20250305"

#: Per agent run. Three is enough for "is this closed", "how crowded", "any festivals" —
#: and few enough that a run stays inside the Phase 10 budget of <3 min and <$1.
MAX_SEARCHES_PER_RUN = 3


def web_search(max_uses: int = MAX_SEARCHES_PER_RUN) -> ServerTool:
    """Claude's web search, capped, and localised to India so results are the ones a
    traveller there would get."""
    return ServerTool(
        {
            "type": WEB_SEARCH_TOOL,
            "name": "web_search",
            "max_uses": max_uses,
            "user_location": {"type": "approximate", "country": "IN"},
        }
    )
