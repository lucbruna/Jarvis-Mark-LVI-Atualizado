"""Build a focused instruction envelope for commands received from Android.

The phone is a remote control surface, not a second chat-only endpoint.  This
module deliberately does not execute anything: it makes the intent explicit
to the desktop session, which still has to call its registered, permission-
aware action tools.
"""
from __future__ import annotations

from collections.abc import Iterable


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
