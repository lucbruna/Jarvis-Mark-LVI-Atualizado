"""Thread-safe, bounded status tracking for commands relayed to the desktop."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path


class CommandTracker:
    """Track remote command delivery without retaining command contents."""

    ALLOWED_STATUSES = frozenset(
        {"queued", "dispatching", "submitted", "completed", "failed", "timeout"}
    )

    def __init__(self, *, ttl_seconds: float = 1800.0, max_items: int = 500, persist_path: str | Path | None = None):
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self.max_items = max(10, int(max_items))
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._persist_path = Path(persist_path) if persist_path else None
        self._load()

    def _prune(self, now: float) -> None:
        expired = [
            key for key, item in self._items.items()
            if now - item["updated_at"] > self.ttl_seconds
        ]
        for key in expired:
            self._items.pop(key, None)
        if len(self._items) > self.max_items:
            oldest = sorted(
                self._items, key=lambda key: self._items[key]["updated_at"]
            )
            for key in oldest[: len(self._items) - self.max_items]:
                self._items.pop(key, None)

    def _load(self) -> None:
        if self._persist_path is None:
            return
        try:
            data = json.loads(self._persist_path.read_text(encoding="utf-8"))
            items = data.get("items", {}) if isinstance(data, dict) else {}
            if isinstance(items, dict):
                now = time.time()
                for k, v in items.items():
                    if isinstance(v, dict) and v.get("command_id"):
                        self._items[str(k)] = v
                self._prune(now)
        except Exception:
            self._items = {}

    def _save(self) -> None:
        if self._persist_path is None:
            return
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._persist_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"items": self._items}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._persist_path)
        except Exception:
            pass

    def create(self) -> str:
        now = time.time()
        command_id = uuid.uuid4().hex
        with self._lock:
            self._prune(now)
            self._items[command_id] = {
                "command_id": command_id,
                "status": "queued",
                "message": "Comando recebido e aguardando processamento no PC.",
                "created_at": now,
                "updated_at": now,
            }
            self._prune(now)
            self._save()
        return command_id

    def update(self, command_id: str, status: str, message: str = "",
               response: str | None = None,
               execution_status: str | None = None) -> bool:
        if status not in self.ALLOWED_STATUSES:
            raise ValueError("Invalid command status")
        if execution_status not in (None, "confirmed", "unverified", "failed"):
            raise ValueError("Invalid execution status")
        now = time.time()
        with self._lock:
            self._prune(now)
            item = self._items.get(str(command_id))
            if item is None:
                return False
            # A late dispatch acknowledgement must never overwrite a final result.
            if (item["status"] in {"completed", "failed", "timeout"}
                    and status != item["status"]):
                return False
            item["status"] = status
            item["message"] = str(message)[:240]
            if response is not None:
                item["response"] = str(response)[:12000]
            if execution_status is not None:
                item["execution_status"] = execution_status
            item["updated_at"] = now
            self._save()
            return True

    def get(self, command_id: str) -> dict | None:
        now = time.time()
        with self._lock:
            self._prune(now)
            item = self._items.get(str(command_id))
            return dict(item) if item is not None else None

    def recent(self, limit: int = 20) -> list[dict]:
        now = time.time()
        limit = max(1, min(int(limit), 100))
        with self._lock:
            self._prune(now)
            items = sorted(self._items.values(), key=lambda x: x.get("updated_at", 0), reverse=True)
            return [dict(x) for x in items[:limit]]
