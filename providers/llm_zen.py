"""
Free-AI ladder — OpenCode Zen free models, then OpenRouter free models.

WHY THIS EXISTS
    Free chat models are generous and flaky in equal measure: each has its
    own small quota, rate limits come and go, and models retire without
    notice. A single-model config breaks in the middle of the user's week —
    first a 429, then a 404 when the model is pulled. So this provider is a
    LADDER across two free catalogues (Zen's and OpenRouter's), in the same
    spirit as core/gemini's ladder: try the rungs in order, rest the ones
    that refuse (429 -> minutes, 404 -> effectively forever, 5xx/network ->
    a breath), remember the one that answered, and only give up when every
    rung in every catalogue refused.

    Zen first because its free tier needs no extra account beyond the key
    the OpenCode CLI already holds; OpenRouter second because its :free
    models answer with a plain API key. Both are spoken to through
    llm_openai.OpenAICompatLLM (one rung = one client with a model name),
    so streaming, tool-call reassembly and error text behave exactly like
    every other cloud provider in this folder.

    A 401/403 is NOT a rung problem — it is that provider's KEY. Resting
    models one by one would spend a round trip per model to learn the same
    thing, so an auth refusal retires the rest of THAT provider's rungs for
    this call and moves on to the next catalogue. Keys can be pasted in the
    panel, or left empty to use the local OpenCode CLI's auth store
    (~/.local/share/opencode/auth.json) — the user is already authenticated
    there, and a key pasted from another provider (the usual cause of a
    401) cannot shadow it when the field is blank.

    Only chat-completions models belong in the default lists: Zen also
    serves some free models through the Responses API (muse-ember-1.1-free,
    subq-savant-1.4-free at the time of writing), which this client does
    not speak. The lists are settings fields: when a catalogue rotates its
    free tier, edit them there, no code change needed.

    Vision is reported as unsupported for now: per-model probing across a
    ladder is a job for the panel's TEST on a single rung, and claiming
    vision a model may not have withholds nothing worse than the screen
    tool — which is dropped for text engines by design. Text/task/coding
    use (sidecar, coding provider, pipeline thinking) is the target here.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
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

# OpenRouter :free fine-tunes of the same families, verified live against
# this machine's key (flint answered 200 while its neighbour 429'd — which
# is precisely why the ladder exists).
DEFAULT_OR_FREE_MODELS = (
    "recursive/flint-v1.1:free",
    "z-ai/glm-5.3:free",
    "nvidia/nemotron-3.5-lightning:free",
    "particle-ai/particle-1:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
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
    """(kind, rest_seconds) for a failed rung. 'auth' retires its provider."""
    msg = str(exc)
    head = msg[:3]
    if head in ("401", "403"):
        return "auth", 0.0
    if head == "429" or "quota" in msg.lower() or "rate-limit" in msg.lower():
        return "quota", _REST_QUOTA
    if head == "404":
        return "gone", _REST_GONE
    return "transient", _REST_TRANSIENT


def _key_from_auth_file(path, provider: str = "opencode") -> str:
    """One provider's key from an OpenCode CLI auth.json, or '' — never logs it."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        entry = data.get(provider) if isinstance(data, dict) else None
        if isinstance(entry, dict):
            return str(entry.get("key") or entry.get("apiKey") or "").strip()
    except Exception:
        pass
    return ""


def _cli_auth_key(provider: str = "opencode", paths=None) -> str:
    """Fallback credential from the local OpenCode CLI's own auth store."""
    if paths is None:
        import os
        paths = []
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            paths.append(Path(xdg) / "opencode" / "auth.json")
        paths += [Path.home() / ".local" / "share" / "opencode" / "auth.json",
                  Path.home() / ".config" / "opencode" / "auth.json"]
    for p in paths:
        k = _key_from_auth_file(p, provider)
        if k:
            return k
    return ""


class ZenLadderLLM:
    """Free rungs across Zen + OpenRouter, resting on failure."""

    def __init__(self, cfg: dict):
        self.base = (cfg.get("base_url") or "https://opencode.ai/zen/v1").strip()
        pasted = (cfg.get("api_key") or "").strip()
        self.key = pasted or _cli_auth_key("opencode")
        self.key_from_cli = bool(self.key and not pasted)
        or_pasted = (cfg.get("openrouter_key") or "").strip()
        self.or_key = or_pasted or _cli_auth_key("openrouter")
        self.or_key_from_cli = bool(self.or_key and not or_pasted)
        self.timeout = float(cfg.get("timeout") or 60.0)
        self._cfg = dict(cfg)
        zen_models = _parse_models(cfg.get("models") or "") or list(DEFAULT_FREE_MODELS)
        or_models = _parse_models(cfg.get("openrouter_models") or "") or list(DEFAULT_OR_FREE_MODELS)
        self._rungs: list[tuple[str, OpenAICompatLLM]] = []
        if self.key:
            for m in zen_models:
                self._rungs.append((f"zen:{m}", self._make_client(self.base, m, self.key)))
        if self.or_key:
            for m in or_models:
                self._rungs.append((f"or:{m}", self._make_client(
                    "https://openrouter.ai/api/v1", m, self.or_key)))
        self._resting: dict[str, float] = {}   # rung label -> monotonic until
        self._preferred: str = ""
        self.last_model: str = ""              # rung that answered last (panel/log)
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

    def _make_client(self, base: str, model: str, key: str) -> OpenAICompatLLM:
        c = dict(self._cfg)
        c.update({"base_url": base, "api_key": key, "model": model,
                  "timeout": self.timeout})
        return OpenAICompatLLM(c)

    # -- rung management ---------------------------------------------------
    def _order(self, now: float | None = None) -> list[tuple[str, OpenAICompatLLM]]:
        """Usable rungs first (preferred first), then resting ones by soonest
        return — the same lesson core/gemini's ladder learned."""
        now = time.monotonic() if now is None else now
        usable = [(lb, c) for lb, c in self._rungs if self._resting.get(lb, 0.0) <= now]
        resting = sorted(
            ((lb, c) for lb, c in self._rungs if self._resting.get(lb, 0.0) > now),
            key=lambda lc: self._resting[lc[0]])
        labels = [lb for lb, _c in usable]
        if self._preferred in labels:
            i = labels.index(self._preferred)
            usable.insert(0, usable.pop(i))
        return usable + resting

    def _rest(self, label: str, seconds: float) -> None:
        self._resting[label] = time.monotonic() + seconds

    def _success(self, label: str) -> None:
        self._preferred = label
        self.last_model = label
        self._resting.pop(label, None)

    # -- one-shot (core/gemini ladder + background calls) -------------------
    def complete(self, messages, tools=None, *, timeout=None,
                 temperature=None) -> tuple[str, list]:
        failures: list[str] = []
        dead_providers: set[str] = set()
        for label, client in self._order():
            prov = label.split(":", 1)[0]
            if prov in dead_providers:
                continue
            try:
                text, calls = client.complete(messages, tools,
                                              timeout=timeout, temperature=temperature)
            except Exception as e:
                kind, rest = _classify(e)
                if kind == "auth":
                    dead_providers.add(prov)
                    failures.append(f"{label} (auth — chave recusada)")
                    continue
                self._rest(label, rest)
                failures.append(f"{label} ({kind})")
                continue
            self._success(label)
            return text, calls
        if not self._rungs:
            raise RuntimeError(
                "no free ladder configured: paste a Zen key or leave the field "
                "empty to use the OpenCode CLI auth on this machine")
        raise RuntimeError("every free model refused: " + "; ".join(failures[:10]))

    # -- streaming (pipeline engine) ----------------------------------------
    async def chat(self, messages, tools=None, *, stream: bool = True,
                   temperature: float | None = None) -> AsyncIterator[dict]:
        """Yield from the first rung that starts; fall through only before
        the first chunk (after that, switching models would speak half a
        sentence twice)."""
        failures: list[str] = []
        dead_providers: set[str] = set()
        for label, client in self._order():
            prov = label.split(":", 1)[0]
            if prov in dead_providers:
                continue
            started = False
            try:
                async for chunk in client.chat(messages, tools, stream=stream,
                                               temperature=temperature):
                    started = True
                    yield chunk
            except Exception as e:
                if started:
                    raise
                kind, rest = _classify(e)
                if kind == "auth":
                    dead_providers.add(prov)
                    failures.append(f"{label} (auth)")
                    continue
                self._rest(label, rest)
                failures.append(f"{label} ({kind})")
                continue
            self._success(label)
            return
        raise RuntimeError("every free model refused: " + "; ".join(failures[:10]))

    # -- panel ----------------------------------------------------------------
    def models(self, timeout: float = 8.0) -> list[str]:
        for _label, client in self._rungs[:1]:
            try:
                return client.models(timeout=timeout)
            except Exception:
                pass
        return [lb for lb, _c in self._rungs]

    def probe(self, check_vision: bool = False) -> tuple[bool, str]:
        if not self._rungs:
            return False, ("No free-ladder key found — paste a Zen/OpenRouter key, "
                           "or sign in with the OpenCode CLI on this machine.")
        import time as _t
        t0 = _t.monotonic()
        try:
            self.complete([{"role": "user", "content": "Reply with the single word: ok"}],
                          timeout=25.0)
        except Exception as e:
            return False, f"{str(e)[:160]}"
        via = ""
        if self.key_from_cli or self.or_key_from_cli:
            via = " (via OpenCode CLI)"
        return True, f"Answered via {self.last_model} in {_t.monotonic() - t0:.2f}s (free ladder{via})"


def _make(cfg: dict) -> ZenLadderLLM:
    return ZenLadderLLM(cfg)


PROVIDER = {
    "id": "opencode_zen",
    "kind": "llm",
    "label": "Free AI ladder (Zen + OpenRouter)",
    "hint": "modelos grátis do Zen e do OpenRouter — acaba um, pula pro próximo até o último funcional",
    "requires": ("httpx",),
    "install": "httpx",
    "needs": (
        Field("base_url", "Zen address", kind="text",
              default="https://opencode.ai/zen/v1",
              hint="Endpoint do Zen (OpenAI-compatible)"),
        Field("api_key", "Zen API key", kind="secret", required=False,
              hint="Chave grátis do Zen (~51 chars). Vazio = usa a autenticação do OpenCode CLI desta máquina"),
        Field("models", "Free models — Zen (ladder)", kind="text",
              default=", ".join(DEFAULT_FREE_MODELS),
              hint="Separados por vírgula, na ordem de tentativa. Edite quando o Zen rotacionar os grátis"),
        Field("openrouter_key", "OpenRouter API key", kind="secret", required=False,
              hint="Vazio = usa a chave OpenRouter do OpenCode CLI desta máquina"),
        Field("openrouter_models", "Free models — OpenRouter (ladder)", kind="text",
              default=", ".join(DEFAULT_OR_FREE_MODELS),
              hint="Modelos :free do OpenRouter, na ordem. Segunda metade da escada"),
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
