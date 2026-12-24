"""Durable local ledger for JARVIS scheduled tasks and reminders.

The OS scheduler remains responsible for firing notifications. This ledger
tracks what JARVIS successfully registered and prevents accidental duplicates.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()
MAX_TASKS = 1000


def _default_path() -> Path:
    return Path.home() / ".jarvis" / "scheduled_tasks.json"


TASKS_PATH = _default_path()


def _read() -> dict:
    try:
        data = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("tasks"), list):
            return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError):
        # A corrupt ledger is not silently overwritten by a new task.
        raise RuntimeError("The JARVIS task ledger is unreadable; preserve the file and repair it first.")
    return {"version": 1, "tasks": []}


def _write(data: dict) -> None:
    TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".tasks-", suffix=".tmp", dir=str(TASKS_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, TASKS_PATH)
        try:
            TASKS_PATH.chmod(0o600)
        except OSError:
            pass
    finally:
        try:
            Path(temp_name).unlink(missing_ok=True)
        except OSError:
            pass


def list_tasks(limit: int = 50) -> list[dict]:
    with _lock:
        tasks = [dict(item) for item in _read()["tasks"]]
    now = datetime.now()
    for item in tasks:
        if item.get("status") != "scheduled":
            continue
        try:
            due = datetime.fromisoformat(str(item.get("due_at", "")))
        except (TypeError, ValueError):
            continue
        if due <= now:
            # The OS scheduler is outside this process. Do not claim completion
            # merely because the due time passed; surface it as unverified.
            item["status"] = "due_unverified"
    tasks.sort(key=lambda item: (item.get("due_at", ""), item.get("created_at", "")))
    return tasks[:max(1, min(int(limit), 200))]


def find_task(task_id: str) -> dict | None:
    wanted = str(task_id or "").strip()
    with _lock:
        for task in _read()["tasks"]:
            if task.get("task_id") == wanted:
                return dict(task)
    return None


def create_task(task_id: str, due_at: str, message: str, scheduler: str) -> tuple[dict, bool]:
    """Create a scheduled task record; returns (record, created)."""
    now = datetime.now().isoformat(timespec="seconds")
    record = {
        "task_id": str(task_id),
        "due_at": str(due_at),
        "message": str(message)[:200],
        "scheduler": str(scheduler)[:40],
        "status": "pending",
        "created_at": now,
        "updated_at": now,
    }
    with _lock:
        data = _read()
        for existing in data["tasks"]:
            if existing.get("task_id") == record["task_id"]:
                return dict(existing), False
        data["tasks"].append(record)
        data["tasks"] = data["tasks"][-MAX_TASKS:]
        _write(data)
    return dict(record), True


def remove_task(task_id: str) -> bool:
    wanted = str(task_id or "").strip()
    with _lock:
        data = _read()
        kept = [item for item in data["tasks"] if item.get("task_id") != wanted]
        if len(kept) == len(data["tasks"]):
            return False
        data["tasks"] = kept
        _write(data)
    return True


def update_task(task_id: str, status: str, scheduler: str | None = None) -> bool:
    if status not in {"pending", "scheduled", "failed", "cancelled", "missing"}:
        raise ValueError("Unsupported task status.")
    wanted = str(task_id or "").strip()
    with _lock:
        data = _read()
        for task in data["tasks"]:
            if task.get("task_id") == wanted:
                task["status"] = status
                task["updated_at"] = datetime.now().isoformat(timespec="seconds")
                if scheduler:
                    task["scheduler"] = str(scheduler)[:40]
                _write(data)
                return True
    return False


def summarize_tasks() -> dict:
    """Return a truthful status summary for all tasks in the ULTRA dashboard."""
    with _lock:
        tasks = [dict(item) for item in _read()["tasks"]]
    now = datetime.now()
    summary = {
        "total": len(tasks),
        "pending": 0,
        "scheduled": 0,
        "due_unverified": 0,
        "failed": 0,
        "cancelled": 0,
        "missing": 0,
        "next_due": None,
    }
    for item in tasks:
        status = str(item.get("status") or "unknown")
        if status == "scheduled":
            try:
                if datetime.fromisoformat(str(item.get("due_at", ""))) <= now:
                    status = "due_unverified"
            except (TypeError, ValueError):
                pass
        if status in summary and status != "total":
            summary[status] += 1
        if status in {"pending", "scheduled"}:
            due_at = str(item.get("due_at") or "")
            if due_at and (summary["next_due"] is None or due_at < summary["next_due"]):
                summary["next_due"] = due_at
    return summary
