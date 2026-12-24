"""Durable, privacy-safe incident journal for JARVIS self-monitoring."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()
MAX_INCIDENTS = 500
INCIDENTS_PATH = Path.home() / ".jarvis" / "incidents.json"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read() -> dict:
    try:
        data = json.loads(INCIDENTS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("incidents"), list):
            return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError):
        raise RuntimeError("The JARVIS incident journal is unreadable; preserve the file and repair it first.")
    return {"version": 1, "incidents": []}


def _write(data: dict) -> None:
    INCIDENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".incidents-", suffix=".tmp", dir=str(INCIDENTS_PATH.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, INCIDENTS_PATH)
        try:
            INCIDENTS_PATH.chmod(0o600)
        except OSError:
            pass
    finally:
        try:
            Path(temp_name).unlink(missing_ok=True)
        except OSError:
            pass


def record_incident(component: str, code: str, message: str, severity: str = "warning") -> dict:
    """Create or update one active incident; callers must pass sanitized text."""
    component = str(component or "unknown")[:64].strip()
    code = str(code or "unknown")[:64].strip()
    message = str(message or "Unspecified diagnostic")[:240].strip()
    severity = str(severity or "warning").lower()
    if not component or not code or severity not in {"info", "warning", "error", "critical"}:
        raise ValueError("Invalid incident metadata.")
    now = _now()
    with _lock:
        data = _read()
        for item in reversed(data["incidents"]):
            if item.get("component") == component and item.get("code") == code and item.get("status") == "active":
                item["last_seen_at"] = now
                item["occurrences"] = min(MAX_INCIDENTS, int(item.get("occurrences", 1)) + 1)
                item["message"] = message
                item["severity"] = severity
                _write(data)
                return dict(item)
        item = {
            "incident_id": uuid.uuid4().hex,
            "component": component,
            "code": code,
            "message": message,
            "severity": severity,
            "status": "active",
            "occurrences": 1,
            "first_seen_at": now,
            "last_seen_at": now,
            "resolved_at": None,
        }
        data["incidents"].append(item)
        data["incidents"] = data["incidents"][-MAX_INCIDENTS:]
        _write(data)
        return dict(item)


def resolve_incident(component: str, code: str) -> int:
    """Resolve active matching incidents only after a successful health check."""
    now = _now()
    changed = 0
    with _lock:
        data = _read()
        for item in data["incidents"]:
            if (
                item.get("component") == str(component)
                and item.get("code") == str(code)
                and item.get("status") == "active"
            ):
                item["status"] = "resolved"
                item["resolved_at"] = now
                changed += 1
        if changed:
            _write(data)
    return changed


def list_incidents(limit: int = 50, status: str | None = None) -> list[dict]:
    with _lock:
        items = [dict(item) for item in _read()["incidents"]]
    if status in {"active", "resolved"}:
        items = [item for item in items if item.get("status") == status]
    items.sort(key=lambda item: item.get("last_seen_at", ""), reverse=True)
    return items[:max(1, min(int(limit), 200))]


def summarize_incidents() -> dict:
    with _lock:
        items = [dict(item) for item in _read()["incidents"]]
    active = [item for item in items if item.get("status") == "active"]
    return {
        "total": len(items),
        "active": len(active),
        "resolved": sum(1 for item in items if item.get("status") == "resolved"),
        "critical": sum(1 for item in active if item.get("severity") == "critical"),
        "errors": sum(1 for item in active if item.get("severity") == "error"),
        "warnings": sum(1 for item in active if item.get("severity") == "warning"),
    }
