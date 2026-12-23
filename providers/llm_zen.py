"""
OpenCode Zen — a free-model ladder behind one OpenAI-compatible endpoint.

WHY THIS EXISTS
    OpenCode Zen serves a rotating set of FREE chat models (price 0 in its
    public catalog at opencode.ai/zen/v1/models) behind one key, but each
    free model has its own small quota and they retire without notice. A
    single-model config therefore breaks in the middle of the user's week:
    first a 429, then a 404 when the model is pulled. The fix is the same
    idea as core/gemini's ladder, applied to Zen: try the models in order,
    rest the ones that refuse (429 -> minutes, 404 -> effectively forever,
    5xx/network -> a breath), remember the one that answered, and only give
    up when every rung refused.

    The HTTP work itself is not duplicated: each rung is an
    llm_openai.OpenAICompatLLM pointed at the same base URL with a different
    model name, so streaming, tool-call reassembly and error text behave
    exactly like every other cloud provider in this folder.

    A 401/403 is NOT a rung problem — it is the key. Resting models one by
    one would spend a round trip per model to learn the same thing, so the
    ladder stops there and says so.

    Only chat-completions models belong in the default list: Zen also
    serves some free models through the Responses API (muse-ember-1.1-free,
    subq-savant-1.4-free at the time of writing), which this client does
    not speak. They fail as a rung would — but listing them would waste a
    404 per call, so they are documented here and excluded by default.
    The list is a settings field: when Zen rotates its free tier, edit it
    there, no code change needed.

    Vision is reported as unsupported for now: per-model probing across a
    ladder is a job for the panel's TEST on a single rung, and claiming
    vision a model may not have withholds nothing worse than the screen
    tool — which is dropped for text engines by design. Text/task/coding
    use (sidecar, coding provider, pipeline thinking) is the target here.
"""
from __future__ import annotations

import time
from typing import AsyncIterator, Optional

from .base import Field
from .llm_openai import OpenAICompatLLM, _int_or

# Free, tool-calling, chat-completions models from Zen's public catalog at
# the time of writing (price 0 input/output). Editable in the panel.
DEFAULT_FREE_MODELS = (
    "big-pickle",
    "mimo-v2.6-flash-free",
    "deepseek-v4.1-flash-free",
    "flint-v1.1-free",
    "nemotron-3.5-super-vl-free",
    "nemotron-3.5-lightning-free",
    "hy4-flash-free",
    "iceman-free",
)

_REST_QUOTA = 300.0      # 429: minutes
_REST_TRANSIENT = 60.0   # 5xx / network / timeout
_REST_GONE = 3600.0      # 404: this model is not coming back soon


def _parse_models(raw) -> list[str]:
    out: list[str] = []
    for chunk in str(raw or "").replace("\n", ",").split(","):
        m = chunk.strip()
        if m and m not in out:
            out.append(m)
    return out


def _classify(exc: Exception) -> tuple[str, float]:
    """(kind, rest_seconds) for a failed rung. 'auth' stops the ladder."""
    msg = str(exc)
    head = msg[:3]
    if head in ("401", "403"):
        return "auth", 0.0
    if head == "429" or "quota" in msg.lower():
        return "quota", _REST_QUOTA
    if head == "404":
        return "gone", _REST_GONE
    return "transient", _REST_TRANSIENT


class ZenLadderLLM:
    """One provider identity, many free rungs, resting on failure."""

    def __init__(self, cfg: dict):
        self.base = (cfg.get("base_url") or "https://opencode.ai/zen/v1").strip()
        self.key = (cfg.get("api_key") or "").strip()
        self.models = _parse_models(cfg.get("models") or "") or list(DEFAULT_FREE_MODELS)
        self.timeout = float(cfg.get("timeout") or 60.0)
        self._cfg = dict(cfg)
        self._clients: dict[str, OpenAICompatLLM] = {}
        self._resting: dict[str, float] = {}   # model -> monotonic until
        self._preferred: str = ""
        self.last_model: str = ""              # which rung answered last (for the panel/log)
        self.caps = {
            "tools": True,
            "tool_format": "openai",
            "vision": False,
            "max_tools": _int_or(cfg.get("max_tools"), None),
            "max_tool_chars": _int_or(cfg.get("max_tool_chars"), None),
            "audio_out": False,
            "barge_in": False,
            "non_blocking": False,
            "resumption": False,
        }

    # -- rung management ---------------------------------------------------
    def _client_for(self, model: str) -> OpenAICompatLLM:
        if model not in self._clients:
            c = dict(self._cfg)
            c.update({"base_url": self.base, "api_key": self.key,
                      "model": model, "timeout": self.timeout})
            self._clients[model] = OpenAICompatLLM(c)
        return self._clients[model]

    def _order(self, now: float | None = None) -> list[str]:
        """Usable rungs first (preferred first), then resting ones by soonest
        return — the same lesson core/gemini's ladder learned: when every
        model is resting, try the ones coming back soonest, not all of them
        in list order including the retired one."""
        now = time.monotonic() if now is None else now
        usable = [m for m in self.models if self._resting.get(m, 0.0) <= now]
        resting = sorted(
            (m for m in self.models if self._resting.get(m, 0.0) > now),
            key=lambda m: self._resting[m])
        if self._preferred in usable:
            usable.remove(self._preferred)
            usable.insert(0, self._preferred)
        return usable + resting

    def _rest(self, model: str, seconds: float) -> None:
        self._resting[model] = time.monotonic() + seconds

    def _success(self, model: str) -> None:
        self._preferred = model
        self.last_model = model
        self._resting.pop(model, None)

    # -- one-shot (core/gemini ladder + background calls) -------------------
    def complete(self, messages, tools=None, *, timeout=None,
                 temperature=None) -> tuple[str, list]:
        failures: list[str] = []
        for model in self._order():
            try:
                text, calls = self._client_for(model).complete(
                    messages, tools, timeout=timeout, temperature=temperature)
            except Exception as e:
                kind, rest = _classify(e)
                if kind == "auth":
                    raise RuntimeError(
                        f"401/403 — the OpenCode Zen key was refused: {str(e)[:160]}. "
                        "Check the key in ENGINE & PROVIDERS.") from None
                self._rest(model, rest)
                failures.append(f"{model} ({kind})")
                continue
            self._success(model)
            return text, calls
        raise RuntimeError("every free Zen model refused: " + "; ".join(failures[:8]))

    # -- streaming (pipeline engine) ----------------------------------------
    async def chat(self, messages, tools=None, *, stream: bool = True,
                   temperature: float | None = None) -> AsyncIterator[dict]:
        """Yield from the first rung that starts; fall through only before
        the first chunk (after that, switching models would speak half a
        sentence twice)."""
        failures: list[str] = []
        for model in self._order():
            started = False
            try:
                async for chunk in self._client_for(model).chat(
                        messages, tools, stream=stream, temperature=temperature):
                    started = True
                    yield chunk
            except Exception as e:
                if started:
                    raise
                kind, rest = _classify(e)
                if kind == "auth":
                    raise RuntimeError(
                        f"401/403 — the OpenCode Zen key was refused: {str(e)[:160]}") from None
                self._rest(model, rest)
                failures.append(f"{model} ({kind})")
                continue
            self._success(model)
            return
        raise RuntimeError("every free Zen model refused: " + "; ".join(failures[:8]))

    # -- panel ----------------------------------------------------------------
    def models(self, timeout: float = 8.0) -> list[str]:
        try:
            return self._client_for(self.models[0]).models(timeout=timeout)
        except Exception:
            return list(self.models)

    def probe(self, check_vision: bool = False) -> tuple[bool, str]:
        if not self.base:
            return False, "No address set."
        if not self.key:
            return False, "No OpenCode Zen key set — get a free one at opencode.ai."
        import time as _t
        t0 = _t.monotonic()
        try:
            self.complete([{"role": "user", "content": "Reply with the single word: ok"}],
                          timeout=25.0)
        except Exception as e:
            return False, f"{str(e)[:140]}"
        return True, f"Answered via {self.last_model} in {_t.monotonic() - t0:.2f}s (free ladder)"


def _make(cfg: dict) -> ZenLadderLLM:
    return ZenLadderLLM(cfg)


PROVIDER = {
    "id": "opencode_zen",
    "kind": "llm",
    "label": "OpenCode Zen (free ladder)",
    "hint": "modelos grátis do OpenCode Zen — se um acaba, pula para o próximo",
    "requires": ("httpx",),
    "install": "httpx",
    "needs": (
        Field("base_url", "Address", kind="text",
              default="https://opencode.ai/zen/v1",
              hint="Endpoint do Zen (OpenAI-compatible)"),
        Field("api_key", "API key", kind="secret", required=False,
              hint="Chave grátis em opencode.ai → Zen. Sem chave, todo modelo recusa (401)"),
        Field("models", "Free models (ladder)", kind="text",
              default=", ".join(DEFAULT_FREE_MODELS),
              hint="Separados por vírgula, na ordem de tentativa. Edite quando o Zen rotacionar os grátis"),
        Field("timeout", "Timeout por tentativa (s)", kind="number", default=60,
              required=False, advanced=True),
        Field("max_tools", "Tool limit", kind="number", default=0,
              required=False, advanced=True,
              hint="0 = no limit"),
    ),
    "caps": {"tools": True, "tool_format": "openai"},
    "factory": _make,
}


def available() -> bool:
    from importlib.util import find_spec
    return find_spec("httpx") is not None
