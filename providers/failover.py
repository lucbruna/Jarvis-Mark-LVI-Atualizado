"""Safe, opt-in failover across configured LLM providers.

A fallback is attempted only if the current provider fails before yielding its
first event. Once text or a tool call has escaped to the caller, retrying could
duplicate speech or execute an action twice, so the error is propagated instead.

Continuous health recovery:
    After a failure a provider is rested for a short, exponentially backed-off
    cooldown instead of being retried on every turn. While a backup is serving
    turns it stays active; when the rested provider's cooldown expires it is
    probed once at the front of the list. If it answers, it is reinstated; if
    not, it rests again and the working provider takes over immediately. No
    event is ever emitted twice, because a probe only advances once a provider
    yields or finishes cleanly.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable


def redact_probe_text(text: str, values: dict | None = None) -> str:
    """Remove stored secrets and URL query tokens from a status/probe message."""
    out = str(text or "")
    for k, v in (values or {}).items():
        if isinstance(v, str) and len(v) >= 4 and any(
                t in str(k).lower() for t in ("key", "token", "secret", "pass")):
            out = out.replace(v, "***")
    out = re.sub(
        r"([?&](?:api_?key|access_token|token|key|secret|password)=)[^&\s]+",
        r"\1***", out, flags=re.IGNORECASE)
    return out[:180]


class FailoverLLM:
    """LLM-compatible wrapper that preserves the primary provider's contract."""

    def __init__(self, primary: Any, fallbacks=(), *, log=None,
                 cooldown: float = 30.0, clock: Callable[[], float] | None = None):
        self.primary = primary
        self.log = log or (lambda message: None)
        self.cooldown = max(0.0, float(cooldown or 0.0))
        self._clock = clock or time.monotonic
        self._unhealthy_until: dict[int, float] = {}
        self._failures: dict[int, int] = {}
        primary_caps = dict(getattr(primary, "caps", {}) or {})
        self.caps = primary_caps
        self.providers = [primary]
        for candidate in fallbacks or ():
            if candidate is None or candidate is primary:
                continue
            caps = dict(getattr(candidate, "caps", {}) or {})
            # A fallback must support every capability the engine exposes from
            # the primary; otherwise the same prompt/tools may become invalid.
            if primary_caps.get("tools") and not caps.get("tools"):
                self.log("[LLM] fallback ignored: provider has no tool support")
                continue
            if primary_caps.get("vision") and not caps.get("vision"):
                self.log("[LLM] fallback ignored: provider has no vision support")
                continue
            if candidate not in self.providers:
                self.providers.append(candidate)
        self.active_provider = primary

    def __getattr__(self, name):
        # Keep provider diagnostics (base URL/model) visible to the pipeline.
        return getattr(self.active_provider, name)

    def _order(self, now: float) -> list[Any]:
        """Working provider first; a rested provider gets one recovery probe."""
        if self.cooldown <= 0:
            return list(self.providers)
        resting_ids = {id(p) for p in self.providers
                       if self._unhealthy_until.get(id(p), 0.0) > now}
        ready = [p for p in self.providers if id(p) not in resting_ids]
        if not ready:
            # Every provider is still cooling — allow a probe of the primary
            # order rather than refusing to answer altogether.
            return list(self.providers)
        # A provider whose cooldown just expired is probed once at the front so
        # the primary can come back automatically once the network recovers.
        recovering = [p for p in ready if self._failures.get(id(p), 0) > 0]
        active = self.active_provider if id(self.active_provider) in {
            id(p) for p in ready} else None
        ordered: list[Any] = []
        seen: set[int] = set()
        for group in (recovering, [active] if active else [], ready):
            for p in group:
                if id(p) not in seen:
                    seen.add(id(p))
                    ordered.append(p)
        return ordered

    def _rest(self, provider: Any, now: float) -> None:
        if self.cooldown <= 0:
            return
        key = id(provider)
        failures = self._failures.get(key, 0) + 1
        self._failures[key] = failures
        delay = min(self.cooldown * (2 ** min(failures - 1, 3)), 300.0)
        self._unhealthy_until[key] = now + delay

    def _recover(self, provider: Any) -> None:
        key = id(provider)
        self._failures.pop(key, None)
        self._unhealthy_until.pop(key, None)
        was_active = self.active_provider
        self.active_provider = provider
        if provider is not self.primary and was_active is self.primary:
            self.log("[LLM] fallback active after primary failure")
        elif provider is self.primary and was_active is not self.primary:
            self.log("[LLM] primary recovered; active provider restored")

    async def chat(self, messages, tools=None, *, stream=True):
        """Yield one provider's events; retry only before the first event."""
        errors = []
        for provider in self._order(self._clock()):
            emitted = False
            try:
                async for event in provider.chat(messages, tools, stream=stream):
                    emitted = True
                    yield event
                self._recover(provider)
                return
            except Exception as exc:
                if emitted:
                    raise
                errors.append(type(exc).__name__)
                self._rest(provider, self._clock())
                self.log(f"[LLM] provider failed before output; trying next "
                         f"({type(exc).__name__})")
                continue
        raise RuntimeError(
            "All configured language-model providers failed "
            f"({', '.join(errors)})."
        ) from None
