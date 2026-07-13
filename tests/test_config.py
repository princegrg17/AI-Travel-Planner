"""Phase 0: credentials fail fast, and the models we pin are the ones we meant."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from planner.config import (
    ORCHESTRATOR_MODEL,
    REVIEW_MODEL,
    WORKER_MODEL,
    MissingCredentials,
    Settings,
)


def test_loads_when_both_keys_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-test")
    settings = Settings.load()
    assert settings.anthropic_api_key == "sk-ant-test"


@pytest.mark.parametrize("missing", ["ANTHROPIC_API_KEY", "GOOGLE_API_KEY"])
def test_missing_key_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """A dead Gemini key must surface before we spend a full Claude pipeline on a
    plan that then has nothing to review it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-test")
    monkeypatch.delenv(missing)

    with pytest.raises(MissingCredentials) as exc:
        Settings.load()

    # The message must name the key and say where to put it — not a bare KeyError.
    assert missing in str(exc.value)
    assert ".env" in str(exc.value)


def test_both_missing_are_reported_together(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(MissingCredentials) as exc:
        Settings.load()
    assert "ANTHROPIC_API_KEY" in str(exc.value)
    assert "GOOGLE_API_KEY" in str(exc.value)


def test_review_model_is_a_different_family_from_the_author() -> None:
    """The entire point of the Review agent (architecture.md §1). If someone
    'simplifies' the critic onto Claude, this test is the tripwire."""
    assert ORCHESTRATOR_MODEL.startswith("claude")
    assert WORKER_MODEL.startswith("claude")
    assert REVIEW_MODEL.startswith("gemini")


def test_review_model_is_pinned_not_floating() -> None:
    """A `-latest` alias can swap the critic's model without a code change, which is
    how a broken-fixture suite quietly starts passing."""
    assert "latest" not in REVIEW_MODEL
