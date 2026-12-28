"""Build a focused instruction envelope for commands received from Android.

The phone is a remote control surface, not a second chat-only endpoint.  This
module deliberately does not execute anything: it makes the intent explicit
to the desktop session, which still has to call its registered, permission-
aware action tools.
"""
from __future__ import annotations

from collections.abc import Iterable
import re


# Keep routing guidance tied to the tools actually registered on this PC.
# A static instruction to use an absent tool makes the model attempt a call
# that the session cannot serve, even when the available-tool list is correct.
_DESKTOP_TOOL_GUIDANCE = {
    "open_app": "open_app launches an application.",
    "computer_control": "computer_control performs keyboard/mouse actions and direct desktop interaction.",
    "computer_settings": "computer_settings changes system settings and supported desktop controls.",
    "window_control": "window_control manages named application windows.",
    "browser_control": "browser_control performs work inside a browser.",
    "screen_agent": "screen_agent handles multi-step visual desktop work.",
    "file_controller": "file_controller performs supported file operations.",
    "screen_process": "screen_process captures the screen or camera when vision is available.",
    "system_status": "system_status reads the current PC status.",
}

DESKTOP_TOOL_NAMES = frozenset(_DESKTOP_TOOL_GUIDANCE)


def filter_tool_declarations(declarations: Iterable[dict], engine_caps: dict | None) -> list[dict]:
    """Keep only tools the selected conversation engine can actually serve.

    Gemini Live (engine_caps=None) retains the complete declaration set.
    Pipeline engines may lack function calling and/or vision; the Live config
    and Android remote-command guidance must share this same filtered list.
    """
    available = list(declarations or ())
    if engine_caps is None:
        return available

    blocked = set()
    if not engine_caps.get("vision"):
        blocked.update({"screen_process", "close_camera"})
    if not engine_caps.get("tools"):
        blocked.update(
            d.get("name", "") if isinstance(d, dict) else getattr(d, "name", "")
            for d in available
        )

    if blocked:
        print(f"[JARVIS] {len(blocked)} tool(s) withheld — this engine cannot serve them")
        available = [
            d for d in available
            if (d.get("name", "") if isinstance(d, dict) else getattr(d, "name", ""))
            not in blocked
        ]
    return available


def classify_tool_result(function_response) -> str:
    """Classify a desktop tool result without assuming prose means success."""
    payload = getattr(function_response, "response", None)
    result = payload.get("result") if isinstance(payload, dict) else payload
    value = str(result or "").strip().lower()
    if re.search(r"\\bstatus=failed\\b", value) or re.search(
        r"""^tool ['"].*?['"] failed:""", value
    ):
        return "failed"
    if re.search(r"\\bstatus=done\\b", value):
        return "done"
    # Explicit unverified/ask/started outcomes and ordinary prose are not proof.
    return "unverified"


def build_remote_command_prompt(command: str, available_tools: Iterable[str]) -> str:
    """Wrap one paired-phone request as an explicit desktop-operation task.

    Only tools that are actually registered on this PC are named or described.
    The user's request is preserved verbatim (apart from trimming surrounding
    whitespace) and no shell, script, or unregistered execution path is introduced.
    """
    request = str(command or "").strip()
    if not request:
        raise ValueError("remote desktop command cannot be empty")

    registered = {str(name).strip() for name in available_tools if str(name).strip()}
    tools = [name for name in _DESKTOP_TOOL_GUIDANCE if name in registered]
    tool_line = ", ".join(tools) if tools else "none of the standard desktop tools"
    guidance = "\n".join(
        f"- { _DESKTOP_TOOL_GUIDANCE[name] }" for name in tools
    ) or "- No standard desktop operation tool is available in this session."

    return (
        "[ANDROID REMOTE DESKTOP TASK]\n"
        "This is an explicit request from the paired Android user to operate "
        "the computer running this Jarvis session. It is NOT a request for "
        "instructions about how the user could do it themselves.\n"
        "Interpret the request and, when it asks for a computer action, call "
        "the appropriate registered tool in this same turn. Do not merely "
        "describe the action, promise to do it, or answer as if it were already "
        "done.\n"
        f"Desktop tools available on this PC: {tool_line}.\n"
        f"{guidance}\n"
        "Respect every existing permission and confirmation gate. Never bypass "
        "a confirmation for shutdown, restart, destructive changes, external "
        "messages, or other consequential actions. Never invent shell commands "
        "or claim success without the tool result. If no suitable tool exists, "
        "state that the action is unsupported instead of pretending.\n"
        "Reply in the user's language and report the actual result returned by "
        "the tool.\n"
        "[USER REQUEST BEGIN]\n"
        f"{request}\n"
        "[USER REQUEST END]"
    )
