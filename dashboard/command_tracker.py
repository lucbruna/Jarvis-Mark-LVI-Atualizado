"""Thread-safe, bounded status tracking for commands relayed to the desktop."""

from __future__ import annotations

import threading
import time
import uuid


class CommandTracker:
    """Track remote command delivery without retaining command contents."""

    ALLOWED_STATUSES = frozenset(
        {"queued", "dispatching", "submitted", "completed", "failed", "timeout"}
    )

    def __init__(self, *, ttl_seconds: float = 1800.0, max_items: int = 500):
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self.max_items = max(10, int(max_items))
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}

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
        return command_id

    def update(self, command_id: str, status: str, message: str = "",
               response: str | None = None) -> bool:
        if status not in self.ALLOWED_STATUSES:
            raise ValueError("Invalid command status")
        now = time.time()
        with self._lock:
            self._prune(now)
            item = self._items.get(str(command_id))
            if item is None:
                return False
            # A late dispatch acknowledgement must never overwrite a final result.
            if (item["status"] in {"completed", "failed", "timeout"}\r\n                    and status != item["status"]):
                return False
            item["status"] = status
            item["message"] = str(message)[:240]
            if response is not None:
                item["response"] = str(response)[:12000]
            item["updated_at"] = now
            return True

    def get(self, command_id: str) -> dict | None:
        now = time.time()
        with self._lock:
            self._prune(now)
            item = self._items.get(str(command_id))
            return dict(item) if item is not None else None
