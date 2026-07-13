"""The HTTP surface. `python -m planner.web` and open the browser.

Three endpoints and one honest constraint:

**A live run takes ~9 minutes.** That is far too long for a request/response, so `POST /api/plan`
is a **stream**: the pipeline runs on a worker thread and every stage it completes is pushed to
the browser as it happens. For a multi-agent system the coordination *is* the product (§10) —
a UI that shows a spinner for nine minutes has hidden the only interesting thing about it.

**A live run also costs ~$1.** So `/api/runs/{id}` replays a saved one instantly and for free,
and it is labelled a replay. A demo that quietly pretends to be planning in real time is the
kind of dishonesty this whole project is built to avoid.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from planner.config import ORCHESTRATOR_MODEL, REVIEW_MODEL, WORKER_MODEL, Settings
from planner.graph import PlanningFailed, plan
from planner.llm import ClaudeLLM, GeminiLLM
from planner.tools.corpus import Corpus
from planner.web import store

log = logging.getLogger("planner.web")

app = FastAPI(title="AI Travel Planner — India")

# The Vite dev server runs on another port. In production the API serves the built frontend
# itself (below) and this does nothing.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

#: 1,460 places and 19,820 listings, parsed once at startup rather than per request. It is
#: read-only after construction, so sharing it across threads is safe.
CORPUS: Corpus | None = None


def corpus() -> Corpus:
    global CORPUS
    if CORPUS is None:
        CORPUS = Corpus.load()
    return CORPUS


class PlanRequest(BaseModel):
    request: str = Field(min_length=1, max_length=1000)


@app.get("/api/health")
def health() -> dict[str, Any]:
    """Also reports whether the keys are present — so the UI can disable the 'plan live'
    button up front rather than letting someone wait for a failure."""
    try:
        Settings.load()
        keys = True
    except Exception:  # noqa: BLE001
        keys = False
    return {
        "ok": True,
        "live_available": keys,
        "models": {"author": ORCHESTRATOR_MODEL, "worker": WORKER_MODEL, "critic": REVIEW_MODEL},
        "places": len(corpus().places),
        "listings": len(corpus().listings),
    }


@app.get("/api/runs")
def list_runs() -> list[dict[str, Any]]:
    return store.index()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    saved = store.load(run_id)
    if saved is None:
        raise HTTPException(404, f"no such run: {run_id}")
    return {**saved, "replay": True}


@app.post("/api/plan")
def create_plan(body: PlanRequest) -> StreamingResponse:
    """Run the real pipeline, streaming progress as newline-delimited JSON.

    NDJSON rather than SSE: the payloads are plain JSON objects, the client is `fetch`, and
    text/event-stream's framing would buy us nothing but a parser to write.
    """
    return StreamingResponse(
        _stream(body.request),
        media_type="application/x-ndjson",
        # Buffering a nine-minute stream would defeat the entire point of it.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _stream(request: str) -> Iterator[str]:
    """The pipeline runs on a worker thread; this generator drains its events.

    `graph.plan()` is synchronous and blocking — deliberately, it is a pipeline, not a
    server. Rather than rewrite it as async to suit the transport, run it where blocking is
    fine and let the queue be the boundary. The planner does not learn about HTTP.
    """
    events: queue.Queue[tuple[str, Any] | None] = queue.Queue()

    def on_progress(stage: str, detail: dict[str, Any]) -> None:
        events.put(("progress", {"stage": stage, **detail}))

    def run_it() -> None:
        try:
            Settings.load()  # both keys, before any work is done
            run = plan(
                request,
                author=ClaudeLLM(model=ORCHESTRATOR_MODEL),
                worker=ClaudeLLM(model=WORKER_MODEL),
                critic=GeminiLLM(model=REVIEW_MODEL),
                corpus=corpus(),
                progress=on_progress,
            )
            run_id = store.save(run, request)
            events.put(("done", {**store.to_dict(run, request, run_id), "replay": False}))
        except PlanningFailed as exc:
            # Not a crash: the planner refusing to invent a trip it cannot ground. The user
            # is owed the reason, in their own words.
            events.put(("failed", {"error": str(exc), "kind": "PlanningFailed"}))
        except Exception as exc:  # noqa: BLE001
            log.exception("planning run crashed")
            events.put(("failed", {"error": str(exc), "kind": type(exc).__name__}))
        finally:
            events.put(None)  # the stream is over, however it ended

    threading.Thread(target=run_it, daemon=True).start()

    while (event := events.get()) is not None:
        kind, payload = event
        yield json.dumps({"type": kind, **payload}, ensure_ascii=False) + "\n"


# -- the built frontend, if it has been built -----------------------------------

_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
if _DIST.is_dir():
    # Mounted last so it never shadows /api. In development the Vite server serves this
    # instead and proxies /api here.
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="frontend")
