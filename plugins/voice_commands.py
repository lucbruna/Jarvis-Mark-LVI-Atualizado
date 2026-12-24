"""JARVIS plugin - custom voice commands mapping."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from core import outcome


def _normalize_phrase(value: str) -> str:
    """Normalize spoken Portuguese phrases without fuzzy substring matches."""
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9_]+", text))


def _match_command(phrase: str, commands: dict) -> tuple[str, str] | None:
    spoken = _normalize_phrase(phrase)
    if not spoken:
        return None
    matches = []
    for saved_phrase, command in commands.items():
        normalized = _normalize_phrase(saved_phrase)
        if normalized and re.search(
                rf"(?<![a-z0-9_]){re.escape(normalized)}(?![a-z0-9_])",
                spoken):
            for occurrence in re.finditer(
                rf"(?<![a-z0-9_]){re.escape(normalized)}(?![a-z0-9_])",
                spoken,
            ):
                prefix = spoken[:occurrence.start()].strip()
                # A spoken negative must never trigger an action. Keep a
                # short window so "não quero abrir..." and "do not open..."
                # are rejected after accent normalization.
                if re.search(
                    r"(?:^|\\s)(?:nao|nunca|jamais|don t|do not|never)"
                    r"(?:\\s+[a-z0-9_]+){0,3}$",
                    prefix,
                ):
                    continue
                matches.append((len(normalized), normalized, str(command)))
                break
    if not matches:
        return None
    longest = max(item[0] for item in matches)
    best = [item for item in matches if item[0] == longest]
    if len({item[2] for item in best}) > 1:
        return ("", "")
    chosen = best[0]
    return chosen[1], chosen[2]


PLUGIN = {
    "name": "voice_commands",
    "description": "Manage spoken shortcuts. Execute resolves the saved phrase and dispatches only through Jarvis registered actions/plugins. Actions: add, list, remove, match, execute.",
    "brief": "Custom voice command mappings.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "add|list|remove|match|execute"},
            "phrase": {"type": "STRING", "description": "Voice phrase (add/match/remove/execute)."},
            "command": {"type": "STRING", "description": "Registered Jarvis tool name to trigger (add)."},
            "arguments_json": {"type": "STRING", "description": "JSON object string with arguments for the mapped Jarvis tool (execute)."},
        },
        "required": ["action"],
    },
    "tier": "extra",
}

_STORE = Path(__file__).resolve().parents[1] / "memory" / "voice_commands.json"


def _load():
    try:
        if _STORE.exists():
            return json.loads(_STORE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"commands": {}}


def _save(d):
    _STORE.parent.mkdir(parents=True, exist_ok=True)
    _STORE.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")



def resolve_command(phrase: str) -> tuple[str, str] | None:
    """Resolve a phrase against the persisted map without executing anything."""
    commands = _load().get("commands", {})
    if not isinstance(commands, dict):
        return None
    return _match_command(phrase, commands)


def run(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = (params.get("action") or "").lower()
    d = _load()
    cmds = d.setdefault("commands", {})
    if action == "add":
        phrase = str(params.get("phrase", "")).strip()
        command = str(params.get("command", "")).strip()
        normalized = _normalize_phrase(phrase)
        if not normalized or not re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", command):
            return outcome.failed(
                "voice_commands",
                "phrase and a valid Jarvis tool identifier are required",
            )
        cmds[normalized] = command
        _save(d)
        return outcome.done("voice_commands", phrase=normalized, tool=command)
    if action == "list":
        lines = [f"- '{k}': {v}" for k, v in cmds.items()]
        return outcome.done("voice_commands", note="\n".join(lines) or "no custom commands", count=len(cmds))
    if action == "remove":
        phrase = _normalize_phrase(params.get("phrase", ""))
        if phrase in cmds:
            del cmds[phrase]
            _save(d)
            return outcome.done("voice_commands", removed=phrase)
        return outcome.failed("voice_commands", f"not found: {phrase}")
    if action == "match":
        phrase = params.get("phrase", "")
        matched = _match_command(phrase, cmds)
        if matched is None:
            return outcome.done("voice_commands", matched=False, command=None)
        matched_phrase, command = matched
        if not matched_phrase:
            return outcome.ask(
                "voice_commands",
                "Two saved phrases match equally. Which command did you mean?",
                matched=False,
            )
        return outcome.done(
            "voice_commands", matched=True, phrase=matched_phrase,
            tool=command, execute_next="Call the named Jarvis tool with its own schema.",
        )
    if action == "execute":
        return outcome.ask(
            "voice_commands",
            "The dispatcher must execute this shortcut through the registered Jarvis tool.",
            phrase=_normalize_phrase(params.get("phrase", "")),
            arguments_type="object",
        )
    return outcome.failed("voice_commands", f"unknown action: {action}")
