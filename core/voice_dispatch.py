"""Safe dispatcher for explicitly invoked custom voice shortcuts.

A shortcut may target only a tool already registered by Jarvis. It cannot name
an arbitrary shell command, import path, or executable.
"""
from __future__ import annotations

import json

from plugins.voice_commands import resolve_command
from core import outcome


def execute_custom_voice_command(
    phrase: str,
    arguments: dict,
    action_registry,
    plugin_registry,
    player=None,
    speak=None,
    session_memory=None,
) -> tuple[str, str]:
    """Run the registered tool mapped to phrase; return (tool_name, result)."""
    match = resolve_command(phrase)
    if match is None:
        return "voice_commands", outcome.failed(
            "voice_commands", "no saved phrase matches the spoken command",
            matched=False,
        )
    mapped_phrase, tool_name = match
    if not mapped_phrase or not tool_name:
        return "voice_commands", outcome.ask(
            "voice_commands", "More than one saved command matches. Which one?",
            matched=False,
        )
    if tool_name == "voice_commands":
        return tool_name, outcome.failed(
            "voice_commands", "custom commands cannot recursively invoke the shortcut manager",
        )
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except (TypeError, ValueError):
            return tool_name, outcome.failed(
                "voice_commands", "arguments_json must contain a valid JSON object",
                target_tool=tool_name,
            )
    if not isinstance(arguments, dict):
        return tool_name, outcome.failed(
            "voice_commands", "arguments must decode to a JSON object",
            target_tool=tool_name,
        )

    if action_registry.has(tool_name):
        context = {
            "player": player,
            "speak": speak,
            "response": None,
            "session_memory": session_memory,
        }
        result = action_registry.run(tool_name, arguments, context)
    elif plugin_registry.has(tool_name):
        result = plugin_registry.run(
            tool_name, arguments, player=player, session_memory=session_memory
        )
    else:
        return tool_name, outcome.failed(
            "voice_commands", "the mapped Jarvis tool is not registered or available",
            target_tool=tool_name,
        )

    return tool_name, result or outcome.unverified(
        "voice_commands", "the target tool returned no result",
        target_tool=tool_name,
    )
