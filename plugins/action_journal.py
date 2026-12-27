"""plugins/action_journal.py — what did JARVIS ask me, and what did I answer?

Every confirmation the gate puts on screen is written to logs/actions.jsonl by
core/confirm, not by the tool that asked. This plugin only reads that file back,
so the assistant can say what happened without inventing a detail.

    "JARVIS, o que você fez hoje?"        -> summary of the last 24 hours
    "mostre as últimas confirmações"      -> the last 10 lines, one per event
"""

from core import journal

PLUGIN = {
    "name": "action_journal",
    "description": (
        "Reads the diary of confirmations JARVIS asked the user: shutdowns, "
        "deletions, messages sent, and whether the user accepted, denied or let "
        "them expire. Use when the user asks what the assistant did, what was "
        "asked of them, or for the action history of the day. Do NOT use for "
        "files, notes or reminders."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "hours": {"type": "INTEGER",
                      "description": "How far back the summary counts, in hours. Default 24."},
            "limit": {"type": "INTEGER",
                      "description": "How many recent events to list, 1 to 50. Default 10."},
        },
        "required": [],
    },
}

_EVENTS = {
    "ask": "pedido",
    "accepted": "aceito",
    "denied": "recusado",
    "expired": "expirou",
    "refused": "negado sem interface",
    "bypassed": "ignorado (modo irrestrito)",
    "failed": "falhou",
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        hours = int(parameters.get("hours") or 24)
        limit = int(parameters.get("limit") or 10)
    except (TypeError, ValueError):
        hours, limit = 24, 10

    try:
        counts = journal.summary(hours)
        events = journal.recent(limit)
    except Exception as e:
        return f"Sir, I could not read the action diary: {e}"

    if not counts and not events:
        text = "Sir, the action diary is empty. Nothing was confirmed yet."
    else:
        parts = [f"{_EVENTS.get(k, k)}: {v}" for k, v in sorted(counts.items())]
        text = f"Last {hours}h — " + (", ".join(parts) or "no events")
        lines = []
        for entry in events[-limit:]:
            what = entry.get("title") or entry.get("tool") or "?"
            when = str(entry.get("at", ""))[11:16]
            lines.append(f"{when} {_EVENTS.get(entry.get('event'), entry.get('event'))}: {what}")
        if lines:
            text += ". Recent: " + " | ".join(lines)

    if player:
        try:
            player.write_log(f"JARVIS: {text}")
        except Exception:
            pass
    return text
