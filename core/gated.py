"""Human-confirmation wrapper for sensitive plugin operations.

The operation is deliberately executed only by core.confirm after the user
presses the HUD confirmation control. The worker callback must not touch Qt
widgets or player methods: core.confirm runs it on a background thread.
"""
from __future__ import annotations

from core import confirm


MAX_DETAIL = 4000


def gate(key: str, title: str, detail: str, run, player=None) -> str:
    """Queue an operation behind a mandatory human confirmation."""
    detail = str(detail or "")
    if len(detail) > MAX_DETAIL:
        return f"Action rejected: confirmation details exceed the {MAX_DETAIL}-character safety limit."
    if not callable(run):
        return "Action rejected: operation is not callable."
    # confirm.request owns the atomic one-pending-action guard. Never use
    # pending_title() as a check-then-act lock.
    return confirm.request(
        key=str(key)[:80],
        title=str(title)[:160],
        detail=detail,
        run=run,
        force=True,
    )
