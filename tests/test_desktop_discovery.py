import io
import json

from fastapi.testclient import TestClient

from dashboard.server import DashboardServer
from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self, _n=None):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_discovery_endpoint_is_public_and_minimal():
    srv = DashboardServer()
    client = TestClient(srv._build_app())
    r = client.get("/api/discovery")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["service"] == "jarvis-mark-lvi"
    assert data["pairing_required"] is True
    assert data["mode"] == "pc_online"
    assert "token" not in json.dumps(data).lower()
    assert "pairing_key" not in json.dumps(data).lower()


def test_ping_endpoint_is_public():
    srv = DashboardServer()
    client = TestClient(srv._build_app())
    r = client.get("/api/ping")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_android_crypto_derives_same_key_as_desktop():
    # The phone derives its AES key with hashlib.pbkdf2_hmac; it must be
    # byte-identical to the desktop's dashboard.server._derive_key or the
    # PC can never decrypt a phone command (400 Decryption failed).
    from dashboard.server import _derive_key as desktop_derive
    from jarvis_mobile.desktop_link import AndroidAesGcm

    assert AndroidAesGcm._derive_key("ABCDEFGH") == desktop_derive("ABCDEFGH")


def test_android_encrypt_roundtrips_through_desktop_decrypt():
    # The phone's pure-Python AES-256-GCM must produce a blob the desktop
    # _decrypt accepts (this path runs with no JNI/JCE on the device).
    from dashboard.server import _decrypt, _derive_key as desktop_derive
    from jarvis_mobile.desktop_link import AndroidAesGcm

    blob = AndroidAesGcm().encrypt("ABCDEFGH", "abra o bloco de notas")
    assert _decrypt(desktop_derive("ABCDEFGH"), blob) == "abra o bloco de notas"
    blob2 = AndroidAesGcm().encrypt("ABCDEFGH", "ação — çãõ é")
    assert _decrypt(desktop_derive("ABCDEFGH"), blob2) == "ação — çãõ é"


def test_paired_device_survives_restart_via_device_login(tmp_path, monkeypatch):
    # Fixed sync: /login issues a device_token persisted to disk; a fresh
    # DashboardServer (PC restart) still accepts it via /api/device-login
    # and mints a working session — no new 8-char code needed.
    import dashboard.server as ds

    monkeypatch.setattr(ds, "DEVICE_SESSIONS_FILE", tmp_path / "device_sessions.json")
    srv = DashboardServer()
    pin = srv.new_key()
    r = TestClient(srv._build_app()).post("/login", json={"pin": pin})
    assert r.status_code == 200
    device_token = r.json()["device_token"]
    assert device_token

    srv2 = DashboardServer()
    client2 = TestClient(srv2._build_app())
    r2 = client2.post("/api/device-login", json={"device_token": device_token})
    assert r2.status_code == 200
    assert r2.json()["key"] == pin
    r3 = client2.get("/api/command/" + "0" * 32,
                     headers={"Authorization": "Bearer " + r2.json()["token"]})
    assert r3.status_code == 404  # authenticated (unknown id), not 401


def test_desktop_link_reconnect_mints_session_from_device_token():
    import json as _json

    def opener(req, timeout=0):
        assert req.full_url.endswith("/api/device-login")
        assert _json.loads(req.data.decode()) == {"device_token": "dev-1"}
        return _Resp({"ok": True, "token": "tok2", "key": "ABCDEFGH"})

    link = DesktopLink("http://127.0.0.1:8000", opener=opener)
    assert link.reconnect("dev-1") is True
    assert link.token == "tok2"
    assert link.pairing_key == "ABCDEFGH"
    assert link.device_token == "dev-1"


def test_desktop_link_probe_accepts_valid_jarvis_discovery():
    def opener(req, timeout=0):
        assert req.full_url.endswith("/api/discovery")
        return _Resp({"ok": True, "service": "jarvis-mark-lvi", "https": True, "port": 8001})

    info = DesktopLink.probe("https://127.0.0.1:8001", opener=opener)
    assert info["base_url"] == "https://127.0.0.1:8001"
    assert info["service"] == "jarvis-mark-lvi"


def test_desktop_link_discover_returns_first_healthy_candidate():
    def opener(req, timeout=0):
        if "bad" in req.full_url:
            raise OSError("offline")
        return _Resp({"ok": True, "service": "jarvis-mark-lvi"})

    info = DesktopLink.discover(
        ["https://bad.local:8001", "https://good.local:8001"],
        opener=opener,
    )
    assert info["base_url"] == "https://good.local:8001"


def test_desktop_link_rejects_non_jarvis_endpoint():
    def opener(req, timeout=0):
        return _Resp({"ok": True, "service": "something-else"})

    try:
        DesktopLink.probe("https://127.0.0.1:8001", opener=opener)
    except DesktopLinkError as e:
        assert "nao reconhecido" in str(e).lower()
    else:
        raise AssertionError("expected DesktopLinkError")
