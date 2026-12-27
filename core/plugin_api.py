"""The four helpers a plugin actually needs: ask a model, ask the user, log, stop.

Every plugin can import `core.gemini` and `core.confirm` directly — this module
just wraps the three calls that are easy to get wrong, so a plugin file stays
short and behaves the same way as the built-in tools:

    from core.plugin_api import ask, ask_json, confirm_request, log

    def run(parameters, player=None, session_memory=None):
        log(player, "Looking that up")
        if not confirm_request("Delete 12 files in Downloads", do_it):
            return "Cancelled."
        ...
        return ask(f"Summarise this in one sentence: {text}")

Why not call the modules yourself:
  * `ask()` never raises and never hangs past its deadline. A plugin that
    crashes on a quota error takes the whole turn down with it.
  * `confirm_request()` puts an irreversible step behind the on-screen gate and
    returns a sentence the model can say out loud, instead of running blind.
  * Both go through whatever provider the user configured, so a plugin keeps
    working on a local model.
"""
from __future__ import annotations

from typing import Callable, Optional

# A plugin's answer is spoken, so it should be short. The voice loop trims long
# text, but a plugin that returns 40 KB wastes a turn and a request.
MAX_RESULT_CHARS = 4000

# Default deadline for a one-shot question. Longer than the plugin run limit on
# purpose: the caller stops waiting on the plugin, not on the model.
ASK_TIMEOUT_MS = 15_000


def ask(prompt: str, *, system: str = "", tier: str = "fast",
        timeout_ms: int = ASK_TIMEOUT_MS, default: str = "") -> str:
    """One question, one string back. Never raises.

    `tier` is "fast" (short decisions, cheapest), "smart" (reasoning, code) or
    "search" (grounded web search). `default` is returned when nothing answered,
    so a caller can test the result instead of catching exceptions.
    """
    text = str(prompt or "").strip()
    if not text:
        return default
    if system:
        text = f"{system.strip()}\n\n{text}"
    try:
        from core import gemini
        tiers = {"fast": gemini.FAST, "smart": gemini.SMART, "search": gemini.SEARCH}
        answer = gemini.text(text, tier=tiers.get(str(tier).lower(), gemini.FAST),
                             timeout_ms=int(timeout_ms))
        return (answer or "").strip()[:MAX_RESULT_CHARS] or default
    except Exception as exc:            # no key, no network, no quota, bad JSON
        print(f"[plugin_api] ask() failed: {exc}")
        return default


def ask_json(prompt: str, *, system: str = "", tier: str = "fast",
             timeout_ms: int = ASK_TIMEOUT_MS, default=None):
    """`ask()`, parsed as JSON. Returns `default` when the answer is not JSON."""
    text = str(prompt or "").strip()
    if not text:
        return default
    if system:
        text = f"{system.strip()}\n\n{text}"
    try:
        from core import gemini
        tiers = {"fast": gemini.FAST, "smart": gemini.SMART, "search": gemini.SEARCH}
        return gemini.as_json(text, tier=tiers.get(str(tier).lower(), gemini.FAST),
                              timeout_ms=int(timeout_ms), default=default)
    except Exception as exc:
        print(f"[plugin_api] ask_json() failed: {exc}")
        return default


def confirm_request(title: str, run: Callable[[], str], *, detail: str = "",
                    key: str = "", force: bool = False,
                    report: Optional[Callable[[str], None]] = None,
                    on_cancel: Optional[Callable[[], None]] = None) -> str:
    """Ask the user on screen before an irreversible step, then run it.

    Returns the sentence to hand back to the model. `run()` itself runs only
    after the user presses CONFIRM. When no interface is available the action is
    NOT done, so a plugin can never delete, pay or send unattended.

    `force=True` asks even in unrestricted mode — use it for anything that
    cannot be undone: payments, passwords, deletions, sending a message.
    """
    try:
        from core import confirm
        return confirm.request(key or title, title, detail, run,
                               report=report, on_cancel=on_cancel, force=force)
    except Exception as exc:
        print(f"[plugin_api] confirm_request() failed: {exc}")
        return (f"I could not ask for confirmation of '{title}', so nothing was done.")


def log(player, text: str) -> None:
    """Write one line to the HUD log. Silently does nothing when headless."""
    if player is None:
        return
    try:
        player.write_log(str(text)[:500])
    except Exception:
        pass


def clip(text: str) -> str:
    """Trim a long result to what the voice loop can usefully say."""
    out = str(text or "").strip()
    return out[:MAX_RESULT_CHARS]
