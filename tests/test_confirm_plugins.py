"""Tests for the mandatory confirmation gate and database write protection."""
import sqlite3

from core import confirm
from core.gated import gate
from plugins import database


def test_gate_does_not_execute_before_confirm(monkeypatch):
    captured = {}
    monkeypatch.setattr(confirm, "request", lambda **kw: captured.update(kw) or "pending")
    ran = []
    assert gate("test", "Sensitive action", "details", lambda: ran.append(True) or "ok") == "pending"
    assert ran == []
    assert captured["force"] is True
    assert callable(captured["run"])


def test_confirm_request_rejects_second_pending_action(monkeypatch):
    import threading
    monkeypatch.setattr(confirm, "_show_cb", lambda *args: None)
    monkeypatch.setattr(confirm, "_pending", None)
    first = confirm.request("one", "First", "", lambda: "one", force=True)
    second = confirm.request("two", "Second", "", lambda: "two", force=True)
    assert "[CONFIRMATION_PENDING]" in first
    assert "[CONFIRMATION_BUSY]" in second
    confirm.cancel_pending("test cleanup")


def test_sqlite_write_is_not_executed_before_approval(tmp_path, monkeypatch):
    path = str(tmp_path / "data.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE records(value TEXT)")
    conn.commit()
    conn.close()

    captured = {}
    monkeypatch.setattr(database, "gate", lambda *a, **kw: captured.update(args=a, kwargs=kw) or "pending")
    result = database.run({"action": "query", "db_path": path,
                           "sql": "INSERT INTO records(value) VALUES ('secret')"})
    assert result == "pending"
    check = sqlite3.connect(path)
    assert check.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    check.close()
    assert callable(captured["kwargs"]["run"])


def test_sqlite_approved_write_commits_transaction(tmp_path):
    path = str(tmp_path / "data.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE records(value TEXT)")
    conn.commit()
    conn.close()
    result = database._sqlite_write(path, "INSERT INTO records(value) VALUES ('approved')")
    assert "status=done" in result
    check = sqlite3.connect(path)
    assert check.execute("SELECT value FROM records").fetchone()[0] == "approved"
    check.close()


def test_sqlite_load_extension_is_rejected(tmp_path):
    result = database.run({"action": "query", "db_path": str(tmp_path / "x.db"),
                           "sql": "SELECT load_extension('evil')"})
    assert "forbidden" in result.lower()
