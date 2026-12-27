"""Build a focused instruction envelope for commands received from Android.

The phone is a remote control surface, not a second chat-only endpoint.  This
module deliberately does not execute anything: it makes the intent explicit
to the desktop session, which still has to call its registered, permission-
aware action tools.
"""
from __future__ import annotations

from collections.abc import Iterable


_DESKTOP_TOOLS = (
    "open_app",
    "computer_control",
    "computer_settings",
    "window_control",
    "browser_control",
    "screen_agent",
    "file_controller",
    "screen_process",
    "system_status",
)


def build_remote_command_prompt(command: str, available_tools: Iterable[str]) -> str:
    """Wrap one paired-phone request as an explicit desktop-operation task.

    Only tools that are actually registered on this PC are named.  The user's
    request is preserved verbatim (apart from trimming surrounding whitespace)
    and no shell, script, or unregistered execution path is introduced.
    """
    request = str(command or "").strip()
    if not request:
        raise ValueError("remote desktop command cannot be empty")

    registered = {str(name).strip() for name in available_tools if str(name).strip()}
    tools = [name for name in _DESKTOP_TOOLS if name in registered]
    tool_line = ", ".join(tools) if tools else "none of the standard desktop tools"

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
        "Use open_app for launching an application; computer_control for "
        "keyboard/mouse input; computer_settings for system controls; "
        "window_control for named application windows; browser_control for "
        "browser work; screen_agent for multi-step visual work. Use only tools "
        "that are actually available.\n"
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
