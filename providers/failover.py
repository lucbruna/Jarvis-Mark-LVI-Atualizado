"""Safe, opt-in failover across configured LLM providers.

A fallback is attempted only if the current provider fails before yielding its
first event. Once text or a tool call has escaped to the caller, retrying could
duplicate speech or execute an action twice, so the error is propagated instead.
"""
from __future__ import annotations

from typing import Any


class FailoverLLM:
    """LLM-compatible wrapper that preserves the primary provider's contract."""

    def __init__(self, primary: Any, fallbacks=(), *, log=None):
        self.primary = primary
        self.log = log or (lambda message: None)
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

    async def chat(self, messages, tools=None, *, stream=True):
        """Yield one provider's events; retry only before the first event."""
        errors = []
        for index, provider in enumerate(self.providers):
            emitted = False
            try:
                async for event in provider.chat(messages, tools, stream=stream):
                    emitted = True
                    self.active_provider = provider
                    yield event
                self.active_provider = provider
                if index:
                    self.log("[LLM] fallback active after primary failure")
                return
            except Exception as exc:
                if emitted:
                    raise
                errors.append(f"{type(exc).__name__}: {exc}")
                if index + 1 < len(self.providers):
                    self.log(f"[LLM] provider {index + 1} failed before output; trying fallback")
                    continue
                raise RuntimeError(
                    "All configured language-model providers failed: "
                    + " | ".join(errors)
                ) from exc
