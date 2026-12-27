"""Local recovery store for Android-to-desktop tasks.

Only opaque task IDs, status, response and the non-secret desktop URL are kept.
Pairing tokens and PINs are deliberately never persisted.
"""
from __future__ import annotations

import re
import sqlite3
import time
import threading
from pathlib import Path


class PendingDesktopTasks:
    TERMINAL = frozenset({"completed", "failed", "timeout", "expired"})
    TASK_ID = re.compile(r"^[0-9a-f]{32}$")

    def __init__(self, data_dir: str | Path, *, ttl_seconds: float = 7 * 24 * 3600):
        root = Path(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.database = root / "jarvis_desktop_tasks.sqlite3"
        self.ttl_seconds = max(300.0, float(ttl_seconds))
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.database, timeout=10.0, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=10000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS desktop_tasks (
                command_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                response TEXT NOT NULL DEFAULT '',
                presented INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_desktop_tasks_updated
                ON desktop_tasks(updated_at);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        columns = {
            row["name"] for row in self._db.execute("PRAGMA table_info(desktop_tasks)")
        }
        if "presented" not in columns:
            self._db.execute(
                "ALTER TABLE desktop_tasks ADD COLUMN presented INTEGER NOT NULL DEFAULT 0"
            )
        self._db.commit()
        try:
            self.database.chmod(0o600)
        except OSError:
            pass

    def set_server_url(self, url: str) -> None:
        from urllib.parse import urlparse
        value = str(url or "").strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("A URL do PC precisa ser HTTPS válida.")
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO settings(key, value) VALUES('desktop_url', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (value,),
            )

    def get_server_url(self) -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM settings WHERE key='desktop_url'"
            ).fetchone()
            return str(row["value"]) if row else ""

    def _prune(self) -> None:
        cutoff = time.time() - self.ttl_seconds
        self._db.execute("DELETE FROM desktop_tasks WHERE updated_at < ?", (cutoff,))
        self._db.execute(
            """
            DELETE FROM desktop_tasks WHERE command_id IN (
                SELECT command_id FROM desktop_tasks
                ORDER BY updated_at DESC LIMIT -1 OFFSET 100
            )
            """
        )

    def save(self, command_id: str, status: str = "queued", message: str = "") -> None:
        if not self.TASK_ID.fullmatch(str(command_id or "")):
            raise ValueError("Identificador de tarefa inválido.")
        now = time.time()
        with self._lock, self._db:
            self._prune()
            self._db.execute(
                """
                INSERT INTO desktop_tasks(command_id,status,message,created_at,updated_at)
                VALUES(?,?,?,?,?)
                ON CONFLICT(command_id) DO UPDATE SET
                    status=excluded.status,message=excluded.message,updated_at=excluded.updated_at
                """,
                (command_id, status, str(message)[:240], now, now),
            )
            self._prune()

    def update(
        self, command_id: str, status: str, message: str = "", response: str | None = None
    ) -> bool:
        if not self.TASK_ID.fullmatch(str(command_id or "")):
            return False
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT status FROM desktop_tasks WHERE command_id=?", (command_id,)
            ).fetchone()
            if row is None:
                return False
            if row["status"] in self.TERMINAL and status != row["status"]:
                return False
            self._db.execute(
                """
                UPDATE desktop_tasks SET status=?,message=?,response=COALESCE(?,response),
                    updated_at=? WHERE command_id=?
                """,
                (str(status)[:32], str(message)[:240],
                 str(response)[:12000] if response is not None else None,
                 time.time(), command_id),
            )
            self._prune()
            return True

    def get(self, command_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                """
                SELECT command_id,status,message,response,created_at,updated_at
                FROM desktop_tasks WHERE command_id=?
                """,
                (command_id,),
            ).fetchone()
            return dict(row) if row else None

    def pending(self) -> list[dict]:
        with self._lock, self._db:
            self._prune()
            rows = self._db.execute(
                """
                SELECT command_id,status,message,response,created_at,updated_at
                FROM desktop_tasks WHERE status NOT IN ('completed','failed','timeout','expired')
                ORDER BY created_at
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def unpresented_completed(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """
                SELECT command_id,status,message,response,created_at,updated_at
                FROM desktop_tasks
                WHERE status='completed' AND presented=0
                ORDER BY updated_at
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_presented(self, command_id: str) -> bool:
        if not self.TASK_ID.fullmatch(str(command_id or "")):
            return False
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE desktop_tasks SET presented=1 WHERE command_id=?",
                (command_id,),
            )
            return cursor.rowcount > 0

    def recent(self, limit: int = 20) -> list[dict]:
        count = max(1, min(int(limit), 50))
        with self._lock:
            rows = self._db.execute(
                """
                SELECT command_id,status,message,response,created_at,updated_at
                FROM desktop_tasks ORDER BY updated_at DESC LIMIT ?
                """,
                (count,),
            ).fetchall()
            return [dict(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()
