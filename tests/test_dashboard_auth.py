"""Phone dashboard pairing-endpoint regressions.

/auto-login hands out a real session for a one-time QR key, so guessing at it
must be rate-limited just like /login, and /login must not 500 on bad JSON.
"""
import pytest
from fastapi.testclient import TestClient

from dashboard import server as ds


@pytest.fixture
def client(monkeypatch):
    srv = ds.DashboardServer()
    monkeypatch.setattr(srv, "_aes_key", lambda key: b"x" * 32)
    with TestClient(srv.app) as c:
        yield c, srv


def test_auto_login_throttles_guesses(client):
    c, _ = client
    for _ in range(ds._LOGIN_MAX_TRIES):
        r = c.get("/auto-login", params={"key": "NONEXISTENT"})
        assert r.status_code == 200
        assert "Link Expired" in r.text

    r = c.get("/auto-login", params={"key": "NONEXISTENT"})
    assert r.status_code == 429
    assert "Too many attempts" in r.json()["error"]


def test_auto_login_valid_key_clears_throttle(client):
    c, srv = client
    for _ in range(ds._LOGIN_MAX_TRIES - 1):
        c.get("/auto-login", params={"key": "WRONGKEY"})

    key = srv.new_key()
    r = c.get("/auto-login", params={"key": key})
    assert r.status_code == 200
    assert "Connecting to JARVIS" in r.text
    assert key not in srv._pending_keys
    assert len(srv._tokens) == 1
    assert len(srv._device_sessions) == 1

    # A single later mistake must not inherit the earlier failures.
    r = c.get("/auto-login", params={"key": "WRONGKEY"})
    assert r.status_code == 200


def test_login_malformed_json_returns_400(client):
    c, _ = client
    r = c.post("/login", content=b"{not json",
               headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
