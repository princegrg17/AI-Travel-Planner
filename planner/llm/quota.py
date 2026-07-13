"""Gemini's rate limits, enforced on our side of the wire.

    5 requests/minute · 250,000 tokens/minute · 20 requests/day

The per-minute limits are a *pacing* problem: wait, then proceed. The daily limit is
a different animal — 20 requests is the entire day's budget for the only critic in the
system, and no amount of waiting gets you a 21st. So the two are handled differently
on purpose:

- **RPM/TPM → block.** Sleep until the sliding window has room. A review that takes an
  extra 12 seconds is fine; a 429 that fails the run is not.
- **RPD → raise `QuotaExhausted`.** Which `agents/review.py` catches and turns into the
  fail-closed path: mechanical checks only, plus an explicit caveat that the judgment
  checks did not run. Note what this rules out — a "just skip review" fallback that
  ships an unqualified pass. Running out of quota must degrade the *claim*, never the
  standard.

The daily count is persisted, because it is a property of the API key and the calendar
day, not of this process. Two runs in the same afternoon share the 20.

**What the daily budget buys:** a run costs up to 1 + MAX_REVISIONS = 3 review calls,
so 20/day is roughly six full planning runs. That is the real reason the broken-fixture
suite (test_review.py) asserts the mechanical checks offline and spends live calls only
on the two fixtures that *require* judgment — a suite that burned the day's quota would
be a suite nobody runs twice.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

log = logging.getLogger("planner.llm.quota")


class QuotaExhausted(RuntimeError):
    """The daily request budget is gone. Not retryable — waiting will not help."""


class Quota:
    def __init__(
        self,
        *,
        rpm: int,
        tpm: int,
        rpd: int,
        state_path: Path | None = None,
        sleep=time.sleep,
        now=time.monotonic,
    ) -> None:
        self.rpm, self.tpm, self.rpd = rpm, tpm, rpd
        self._state_path = state_path
        self._sleep, self._now = sleep, now
        self._lock = threading.Lock()
        self._requests: deque[float] = deque()  # timestamps, last 60s
        self._tokens: deque[tuple[float, int]] = deque()  # (timestamp, tokens), last 60s

    # -- the daily budget, persisted across processes -------------------------

    def _read_day(self) -> tuple[str, int]:
        today = date.today().isoformat()
        if not self._state_path or not self._state_path.exists():
            return today, 0
        try:
            saved = json.loads(self._state_path.read_text())
        except (OSError, ValueError):
            return today, 0  # a corrupt counter must not brick the planner
        return (today, saved.get("count", 0)) if saved.get("date") == today else (today, 0)

    @property
    def used_today(self) -> int:
        return self._read_day()[1]

    @property
    def remaining_today(self) -> int:
        return max(0, self.rpd - self.used_today)

    def _spend_day(self) -> None:
        today, count = self._read_day()
        if self._state_path:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps({"date": today, "count": count + 1}))

    # -- the call gate -------------------------------------------------------

    def acquire(self, estimated_tokens: int) -> None:
        """Block until this call fits the per-minute windows. Raise if the day is gone.

        Called *before* the request, so `estimated_tokens` is necessarily an estimate;
        `record()` corrects the window afterwards with the real count.
        """
        with self._lock:
            if self.remaining_today <= 0:
                raise QuotaExhausted(
                    f"Gemini daily limit reached ({self.rpd} requests/day). "
                    "The judgment checks cannot run again until tomorrow; "
                    "mechanical checks still apply."
                )

            while True:
                self._evict()
                over_rpm = len(self._requests) >= self.rpm
                over_tpm = self._used_tokens() + estimated_tokens > self.tpm
                if not (over_rpm or over_tpm):
                    break
                wait = 60.0 - (self._now() - self._requests[0]) + 0.05
                log.info(
                    "gemini quota: waiting %.1fs (%s)",
                    wait,
                    "rpm" if over_rpm else "tpm",
                )
                self._sleep(max(wait, 0.05))

            now = self._now()
            self._requests.append(now)
            self._tokens.append((now, estimated_tokens))
            self._spend_day()

    def record(self, actual_tokens: int) -> None:
        """Replace the estimate with what the call actually cost."""
        with self._lock:
            if self._tokens:
                ts, _ = self._tokens.pop()
                self._tokens.append((ts, actual_tokens))

    def _evict(self) -> None:
        cutoff = self._now() - 60.0
        while self._requests and self._requests[0] <= cutoff:
            self._requests.popleft()
        while self._tokens and self._tokens[0][0] <= cutoff:
            self._tokens.popleft()

    def _used_tokens(self) -> int:
        return sum(t for _, t in self._tokens)
