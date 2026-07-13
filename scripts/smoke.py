"""Phase 0 smoke test: prove both providers answer before building anything on them.

    python scripts/smoke.py

Exits non-zero if either provider fails. This is the gate for Phase 0 — the review
loop's whole value rests on the two families being independently reachable.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from planner.config import (  # noqa: E402
    ORCHESTRATOR_MODEL,
    REVIEW_MODEL,
    WORKER_MODEL,
    MissingCredentials,
    Settings,
)

PROMPT = "Reply with exactly one word: OK"


def check_claude(settings: Settings, model: str) -> tuple[bool, str, float]:
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    start = time.perf_counter()
    response = client.messages.create(
        model=model,
        max_tokens=16,
        messages=[{"role": "user", "content": PROMPT}],
    )
    elapsed = time.perf_counter() - start
    text = next((b.text for b in response.content if b.type == "text"), "")
    return True, f"{response.model} -> {text.strip()!r}", elapsed


def check_gemini(settings: Settings) -> tuple[bool, str, float]:
    from google import genai

    client = genai.Client(api_key=settings.google_api_key)
    start = time.perf_counter()
    response = client.models.generate_content(model=REVIEW_MODEL, contents=PROMPT)
    elapsed = time.perf_counter() - start
    return True, f"{REVIEW_MODEL} -> {(response.text or '').strip()!r}", elapsed


def main() -> int:
    try:
        settings = Settings.load()
    except MissingCredentials as exc:
        print(f"FAIL  startup\n{exc}")
        return 1

    checks = [
        ("Claude (orchestrator)", lambda: check_claude(settings, ORCHESTRATOR_MODEL)),
        ("Claude (worker)", lambda: check_claude(settings, WORKER_MODEL)),
        ("Gemini (review)", lambda: check_gemini(settings)),
    ]

    failures = 0
    for label, check in checks:
        try:
            _, detail, elapsed = check()
            print(f"OK    {label:<24} {detail}  ({elapsed:.2f}s)")
        except Exception as exc:  # noqa: BLE001 — a smoke test reports, it doesn't raise
            failures += 1
            print(f"FAIL  {label:<24} {type(exc).__name__}: {exc}")

    print()
    if failures:
        print(f"{failures} of {len(checks)} providers unreachable.")
        return 1
    print("All providers reachable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
