"""Gemini ladder cooldown regressions.

A refused API key is not a model's fault: no rung may be rested for it.
An overloaded Live model, on the other hand, should be rested for the shorter
availability window rather than treated as permanently gone.
"""
import time

import pytest

from core import gemini
from core.tasks import brain


@pytest.fixture
def fresh_cooldowns(monkeypatch):
    cool = {}
    gone = set()
    monkeypatch.setattr(gemini, "_cooldown", cool)
    monkeypatch.setattr(gemini, "_gone", gone)
    return cool, gone


@pytest.mark.parametrize("err", [
    "403 PERMISSION_DENIED: API key not valid",
    "400 INVALID_ARGUMENT: api_key_invalid",
])
def test_note_live_failure_ignores_key_errors(fresh_cooldowns, err):
    cool, gone = fresh_cooldowns
    assert gemini.note_live_failure(gemini.LIVE, err) is False
    assert cool == {}
    assert gone == set()


@pytest.mark.parametrize("err", [
    "503 Service Unavailable",
    "504 DEADLINE_EXCEEDED",
])
def test_note_live_failure_rests_unavailable(fresh_cooldowns, err):
    cool, gone = fresh_cooldowns
    assert gemini.note_live_failure(gemini.LIVE, err) is True
    assert gemini._cooling(gemini.LIVE)
    assert gemini.LIVE not in gone
    remaining = cool[gemini.LIVE] - time.monotonic()
    assert remaining > gemini._COOLDOWN_SECONDS
    assert remaining <= gemini._UNAVAILABLE_SECONDS + 1


def test_note_live_failure_rests_gone_long(fresh_cooldowns):
    cool, gone = fresh_cooldowns
    assert gemini.note_live_failure(
        gemini.LIVE, "403 PERMISSION_DENIED: model not allowed"
    ) is True
    assert gemini.LIVE in gone
    assert cool[gemini.LIVE] - time.monotonic() > gemini._UNAVAILABLE_SECONDS


def test_brain_ask_key_error_tries_next_rung_without_cooling(fresh_cooldowns, monkeypatch):
    cool, gone = fresh_cooldowns
    rungs = [m for m in gemini._LADDERS[gemini.SMART]
             if m != gemini.LIVE and not m.startswith(gemini.PROVIDER_PREFIX)]
    assert len(rungs) >= 2
    tried = []

    def fake_ask(model, system, turns, decls):
        tried.append(model)
        if model == rungs[0]:
            raise RuntimeError("403 PERMISSION_DENIED: API key not valid")
        return {"text": "ok", "calls": []}

    monkeypatch.setattr(gemini, "api_key", lambda: "fake-key")
    monkeypatch.setattr(gemini, "_provider_rungs", lambda tier: [])
    monkeypatch.setattr(brain, "_ask_gemini", fake_ask)

    out = brain.ask("sys", [{"role": "user", "text": "hi"}], None)
    assert out == {"text": "ok", "calls": []}
    assert tried[:2] == rungs[:2]
    assert cool == {}
    assert gone == set()
