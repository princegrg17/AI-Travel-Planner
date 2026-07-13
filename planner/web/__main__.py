"""`python -m planner.web` — serve the planner on http://localhost:8000."""

from __future__ import annotations

import logging

import uvicorn

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    uvicorn.run("planner.web.api:app", host="127.0.0.1", port=8000, reload=False)
