"""Small thread-safe gate for spoken residential-security announcements."""
from __future__ import annotations

import threading
import time


class SecurityAnnouncementGate:
    """Allow one spoken announcement per normalized event during its cooldown.

    The visual event feed remains untouched; only repeated voice announcements
    are suppressed. Safe to call from the residential monitor worker thread.
    """

    def __init__(self, cooldown_seconds: float = 20.0, max_entries: int = 256):
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.max_entries = max(8, int(max_entries))
        self._last_announced: dict[str, float] = {}
        self._lock = threading.Lock()

    def should_announce(self, message: str, now: float | None = None) -> bool:
        key = " ".join(str(message or "").casefold().split())[:240]
        if not key:
            return False
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            previous = self._last_announced.get(key)
            if previous is not None and current - previous < self.cooldown_seconds:
                return False
            self._last_announced[key] = current
            if len(self._last_announced) > self.max_entries:
                cutoff = current - self.cooldown_seconds
                self._last_announced = {
                    item: stamp for item, stamp in self._last_announced.items()
                    if stamp >= cutoff
                }
                while len(self._last_announced) > self.max_entries:
                    oldest = min(self._last_announced, key=self._last_announced.get)
                    del self._last_announced[oldest]
            return True
