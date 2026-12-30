"""Phone dashboard pairing-endpoint regressions.

/auto-login hands out a real session for a one-time QR key, so guessing at it
must be rate-limited just like /login, and /login must not 500 on bad JSON.
"""
import pytest
from fastapi.testclient import TestClient

from dashboard import server as ds


@pytest.fixture
def client(monkeypatch, tmp_path):
    # Nunca ler/gravar os pareamentos reais do usuário em memory/device_sessions.json.
    monkeypatch.setattr(ds, "DEVICE_SESSIONS_FILE", tmp_path / "device_sessions.json")
    srv = ds.DashboardServer()
    monkeypatch.setattr(srv, "_aes_key", lambda key: b"x" * 32)
    with TestClient(srv.app) as c:
        yield c, srv


def test_uvicorn_log_config_survives_consoleless_pythonw(monkeypatch):
    """pythonw.exe has sys.stdout = None; uvicorn's formatter calls isatty()."""
    import uvicorn

    cfg = ds._uvicorn_log_config()
    assert cfg is not None
    assert cfg is not uvicorn.config.LOGGING_CONFIG
    assert all(
        f.get("use_colors") is False
        for f in cfg["formatters"].values()
        if isinstance(f, dict) and "()" in f
    )

    monkeypatch.setattr("sys.stdout", None)
    monkeypatch.setattr("sys.stderr", None)
    uvicorn.Config(
        ds.FastAPI(), log_config=ds._uvicorn_log_config(), log_level="warning"
    ).configure_logging()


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



def test_remote_access_login_page_accepts_eight_character_session_key(client):
    c, srv = client
    key = srv.new_key()
    assert len(key) == 8

    page = c.get("/login")
    assert page.status_code == 200
    assert 'maxlength="8"' in page.text
    assert 'placeholder="· · · · · · · ·"' in page.text
    assert "inp.value.length === 8" in page.text
    assert "key.length !== 8" in page.text

    # The exact eight-character key shown by the desktop must authenticate.
    response = c.post("/login", json={"pin": key})
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_health_endpoint_is_public(client):
    """The PC overlay's Testar Conexão button must not need a pairing key."""
    c, _ = client
    r = c.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["status"] == "online"
    assert r.json()["service"] == "jarvis-mark-lvi"


def test_redirector_forwards_post_and_answers_health():
    """POST /login to the manual http://IP:8000 address gets 307, not 405."""
    srv = ds.DashboardServer()
    with TestClient(srv._build_redirect_app(), base_url="http://127.0.0.1:8000") as c:
        r = c.post("/login", json={"pin": "ABCD2345"}, follow_redirects=False)
        assert r.status_code == 307
        assert r.headers["location"].startswith("https://")
        assert r.headers["location"].endswith(":8001/login")
        assert c.get("/health").json()["ok"] is True
