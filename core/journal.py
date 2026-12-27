"""core/journal.py — the diary of every question JARVIS asked the user.

One line of JSON per event, appended to logs/actions.jsonl:

    {"at": "2026-12-27T14:02:11", "event": "ask", "tool": "shutdown",
     "title": "Shut this computer down", "origin": "pc", "forced": true}
    {"at": "2026-12-27T14:02:19", "event": "accepted", "tool": "shutdown"}

Why a file and not memory: this is the record a user looks at *after* something
happened. It survives a restart, it can be read with any editor, and it never
answers back to the model — the assistant cannot edit what it did, because the
lines are written by core/confirm, not by the tool.

What is recorded, and what is not:
    event   ask | accepted | denied | expired | refused | bypassed | failed
    tool    the confirmation key (e.g. "shutdown") or the plugin name
    origin  "pc" or "phone" — where the answer came from
    title   what the user saw, so the line makes sense months later
    result  the first 200 characters of what the action returned

Arguments are NOT recorded: they can hold passwords, file contents and private
text. The tool name and the title are enough to answer "what did it do".

Rotation: past MAX_BYTES the file is renamed to actions.jsonl.1 (replacing the
previous one) and a new file starts. Two files are kept, on purpose — a diary
that grows without limit is a disk problem, and a diary with a month of history
is a privacy problem.
"""
from __future__ import annotations

import datetime
import json
import threading
from pathlib import Path

from core import paths

MAX_BYTES = 2 * 1024 * 1024
MAX_RESULT_CHARS = 200

_lock = threading.Lock()


def journal_file() -> Path:
    return paths.data("logs", "actions.jsonl")


def write(event: str, **fields) -> None:
    """Append one event. Never raises: a diary that breaks the assistant is worse
    than no diary at all."""
    record = {"at": datetime.datetime.now().isoformat(timespec="seconds"),
              "event": str(event or "unknown")[:24]}
    for key, value in fields.items():
        if value is None or value == "":
            continue
        if key == "result":
            record[key] = str(value)[:MAX_RESULT_CHARS]
        elif isinstance(value, bool):
            record[key] = value
        else:
            record[key] = str(value)[:120]
    line = json.dumps(record, ensure_ascii=False)
    try:
        with _lock:
            target = journal_file()
            target.parent.mkdir(parents=True, exist_ok=True)
            _rotate(target)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except OSError:
        pass


def _rotate(target: Path) -> None:
    try:
        if target.exists() and target.stat().st_size > MAX_BYTES:
            target.replace(target.with_suffix(".jsonl.1"))
    except OSError:
        pass


def recent(limit: int = 20) -> list[dict]:
    """The last `limit` events, oldest first. Broken lines are skipped."""
    try:
        limit = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        limit = 20
    lines: list[str] = []
    try:
        with journal_file().open("r", encoding="utf-8") as handle:
            lines = handle.readlines()[-limit:]
    except OSError:
        return []
    out: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def summary(hours: int = 24) -> dict:
    """How many of each event in the last `hours`. One pass, no date library."""
    try:
        hours = max(1, int(hours))
    except (TypeError, ValueError):
        hours = 24
    cutoff = (datetime.datetime.now()
              - datetime.timedelta(hours=hours)).isoformat(timespec="seconds")
    counts: dict[str, int] = {}
    for entry in recent(500):
        if str(entry.get("at", "")) < cutoff:
            continue
        key = str(entry.get("event", "unknown"))
        counts[key] = counts.get(key, 0) + 1
    return counts
