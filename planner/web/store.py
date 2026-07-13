"""Saved runs, on disk. The reason the UI is affordable to build and to demo.

A planning run takes ~9 minutes and costs ~$1. A web page that plans on every click is a
money faucet, and a UI you cannot develop without spending a dollar per refresh is a UI that
gets built badly. So every live run is written here, and the API can replay one instantly,
offline, for free.

**A replay is a record, not a simulation.** It is the exact `Run` the pipeline produced —
same itinerary, same failed checks, same cost — served from disk. It is honest about being
one (`replay: true`), because a demo that quietly pretends to be doing work in real time is
the kind of thing that makes a whole project untrustworthy.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from planner.config import ROOT
from planner.graph import Attempt, Run
from planner.models import Itinerary, ReviewResult

RUNS_DIR = ROOT / "data" / "runs"


def _dir(runs_dir: Path | None) -> Path:
    """Resolved per call, never as a default argument.

    `def save(..., runs_dir: Path = RUNS_DIR)` binds the module value **at import**, so a test
    that redirects `store.RUNS_DIR` to a tmp dir would be silently ignored — and the tests
    wrote into the real `data/runs/`, polluting the gallery they were meant to be isolated
    from. Caught by exactly that: the "two saved runs" test found three.
    """
    return runs_dir if runs_dir is not None else RUNS_DIR


def save(run: Run, request: str, *, runs_dir: Path | None = None) -> str:
    """Persist a completed run. Returns its id."""
    runs_dir = _dir(runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = _new_id(request)
    (runs_dir / f"{run_id}.json").write_text(
        json.dumps(to_dict(run, request, run_id), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return run_id


def load(run_id: str, *, runs_dir: Path | None = None) -> dict[str, Any] | None:
    # `run_id` arrives from a URL. Anything but our own id shape is refused rather than
    # joined onto a path — a store that will read `../../.env` if asked nicely is a hole.
    if not _ID_RE.fullmatch(run_id):
        return None
    path = _dir(runs_dir) / f"{run_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def index(*, runs_dir: Path | None = None) -> list[dict[str, Any]]:
    """Every saved run, newest first — enough to list them, not the whole itinerary."""
    runs_dir = _dir(runs_dir)
    if not runs_dir.is_dir():
        return []
    runs = []
    for path in runs_dir.glob("*.json"):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue  # a half-written file is not a reason to break the gallery
        runs.append(
            {
                "id": run["id"],
                "request": run["request"],
                "created_at": run["created_at"],
                "passed": run["passed"],
                "days": len(run["itinerary"]["days"]),
                "cities": _cities(run),
                "total_inr": run["itinerary"]["budget"]["total"],
                "cost_usd": run["cost_usd"],
                "seconds": run["seconds"],
            }
        )
    return sorted(runs, key=lambda r: r["created_at"], reverse=True)


def to_dict(run: Run, request: str, run_id: str) -> dict[str, Any]:
    """The whole run, as the API serves it.

    `passed`, `gaps` and `checks` travel with the plan rather than being derivable from it:
    the point of this project is a *checked* itinerary, and a client that receives only the
    days has been handed the easy half.
    """
    return {
        "id": run_id,
        "request": request,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "passed": run.passed,
        "revisions": run.revisions,
        "cost_usd": round(run.cost_usd, 4),
        "seconds": round(run.seconds, 1),
        "gaps": run.gaps,
        "itinerary": json.loads(run.itinerary.model_dump_json()),
        "review": json.loads(run.review.model_dump_json()),
        "attempts": [_attempt(a) for a in run.attempts],
    }


def _attempt(a: Attempt) -> dict[str, Any]:
    return {
        "n": a.n,
        "reran": sorted(a.reran),
        "passed": a.passed,
        "failed": a.failed,
        "seconds": round(a.seconds, 1),
        "cost_usd": a.cost_usd,
    }


def _cities(run: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for day in run["itinerary"]["days"]:
        if day["city"] not in seen:
            seen.append(day["city"])
    return seen


_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9-]{1,40}")


def _new_id(request: str) -> str:
    """Sortable, and readable at a glance in the runs directory."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "-", request.lower()).strip("-")[:40].strip("-")
    return f"{stamp}-{slug or 'trip'}"


# -- reading a saved run back as real objects (the tests use this) --------------


def as_run(saved: dict[str, Any]) -> tuple[Itinerary, ReviewResult]:
    """Round-trip the two contracts that matter. If a saved run cannot become an `Itinerary`
    and a `ReviewResult` again, it was never a record of anything."""
    return (
        Itinerary.model_validate(saved["itinerary"]),
        ReviewResult.model_validate(saved["review"]),
    )
