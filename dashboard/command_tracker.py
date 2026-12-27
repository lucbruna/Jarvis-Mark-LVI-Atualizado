"""Durable, bounded status tracking for commands relayed to the desktop."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path


class CommandTracker:
    """Persist remote task state without retaining command contents."""

    ALLOWED_STATUSES = frozenset(
        {"queued", "dispatching", "submitted", "completed", "failed", "timeout"}
    )
    TERMINAL_STATUSES = frozenset({"completed", "failed", "timeout"})

    def __init__(
        self,
        *,
        ttl_seconds: float = 1800.0,
        max_items: int = 500,
        db_path: str | Path | None = None,
    ):
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self.max_items = max(10, int(max_items))
        self._lock = threading.RLock()
        self._db_path = str(db_path) if db_path is not None else ":memory:"
        if self._db_path != ":memory:":
            Path(self._db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            self._db_path, timeout=10.0, check_same_thread=False
        )
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA busy_timeout=10000")
            if self._db_path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS remote_commands (
                    command_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    response TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_remote_commands_updated "
                "ON remote_commands(updated_at)"
            )
            self._db.commit()
        if self._db_path != ":memory:":
            try:
                Path(self._db_path).chmod(0o600)
            except OSError:
                pass

    def _prune(self, now: float) -> None:
        cutoff = now - self.ttl_seconds
        self._db.execute(
            "DELETE FROM remote_commands WHERE updated_at < ?", (cutoff,)
        )
        excess = self._db.execute(
            "SELECT COUNT(*) FROM remote_commands"
        ).fetchone()[0] - self.max_items
        if excess > 0:
            self._db.execute(
                """
                DELETE FROM remote_commands
                WHERE command_id IN (
                    SELECT command_id FROM remote_commands
                    ORDER BY updated_at ASC LIMIT ?
                )
                """,
                (excess,),
            )

    def create(self) -> str:
        now = time.time()
        command_id = uuid.uuid4().hex
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._prune(now)
                self._db.execute(
                    """
                    INSERT INTO remote_commands
                    (command_id, status, message, response, created_at, updated_at)
                    VALUES (?, 'queued', ?, NULL, ?, ?)
                    """,
                    (
                        command_id,
                        "Comando recebido e aguardando processamento no PC.",
                        now,
                        now,
                    ),
                )
                self._prune(now)
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return command_id

    def update(
        self,
        command_id: str,
        status: str,
        message: str = "",
        response: str | None = None,
    ) -> bool:
        if status not in self.ALLOWED_STATUSES:
            raise ValueError("Invalid command status")
        now = time.time()
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._prune(now)
                row = self._db.execute(
                    "SELECT status FROM remote_commands WHERE command_id = ?",
                    (str(command_id),),
                ).fetchone()
                if row is None:
                    self._db.commit()
                    return False
                if row["status"] in self.TERMINAL_STATUSES and status != row["status"]:
                    self._db.commit()
                    return False
                if response is None:
                    self._db.execute(
                        """
                        UPDATE remote_commands
                        SET status = ?, message = ?, updated_at = ?
                        WHERE command_id = ?
                        """,
                        (status, str(message)[:240], now, str(command_id)),
                    )
                else:
                    self._db.execute(
                        """
                        UPDATE remote_commands
                        SET status = ?, message = ?, response = ?, updated_at = ?
                        WHERE command_id = ?
                        """,
                        (
                            status,
                            str(message)[:240],
                            str(response)[:12000],
                            now,
                            str(command_id),
                        ),
                    )
                self._db.commit()
                return True
            except Exception:
                self._db.rollback()
                raise

    def get(self, command_id: str) -> dict | None:
        now = time.time()
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._prune(now)
                row = self._db.execute(
                    """
                    SELECT command_id, status, message, response, created_at, updated_at
                    FROM remote_commands WHERE command_id = ?
                    """,
                    (str(command_id),),
                ).fetchone()
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            return dict(row) if row is not None else None

    def close(self) -> None:
        with self._lock:
            self._db.close()
