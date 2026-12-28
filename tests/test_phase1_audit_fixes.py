"""Testes das correções da Fase 1 da auditoria (facial, computer_use, confirmação, dashboard, Stop All)."""
from __future__ import annotations

import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import confirm, stop_all
from plugins import computer_use, face_auth


# ── 1.1 Reconhecimento facial: identidade ≠ bloqueio ────────────────────────

def test_face_auth_unlock_never_locks_workstation(monkeypatch):
    locks = []
    monkeypatch.setattr(face_auth, "_lock_workstation",
                        lambda: (locks.append(1), (True, "locked"))[1])
    res = face_auth.run({"action": "unlock", "pin": "1234"})
    assert "status=failed" in res
    assert "Windows Hello" in res
    assert locks == []
    assert "unlock" not in face_auth.PLUGIN["parameters"]["properties"]["action"]["enum"]


def test_face_auth_watch_and_pin_never_lock(monkeypatch):
    locks = []
    monkeypatch.setattr(face_auth, "_lock_workstation",
                        lambda: (locks.append(1), (True, "locked"))[1])
    monkeypatch.setattr(face_auth.face_engine, "recognize_from_camera",
                        lambda **kw: {"ok": True, "recognized": True,
                                      "name": "Owner", "confidence": 20.0})
    monkeypatch.setattr(face_auth, "_settings",
                        lambda: {"camera_index": 0, "threshold": 70.0, "owner_name": "Owner"})
    monkeypatch.setattr(face_auth, "verify_pin", lambda pin: True)
    assert "status=started" in face_auth.run({"action": "watch"})
    face_auth._watch_thread.join(timeout=5)
    assert "status=done" in face_auth.run({"action": "verify_pin", "pin": "1234"})
    assert locks == []


def test_face_auth_explicit_lock_still_works(monkeypatch):
    locks = []
    monkeypatch.setattr(face_auth, "_lock_workstation",
                        lambda: (locks.append(1), (True, "locked"))[1])
    assert "status=done" in face_auth.run({"action": "lock"})
    assert len(locks) == 1


def test_docs_do_not_promise_face_unlock():
    for rel in ("readme.md", "docs/SUPREME_FEATURES.md", "plugins/face_auth.py"):
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        low = " ".join(text.casefold().split())
        assert "auto-unlock" not in low or "não" in low or "not" in low
        assert "windows hello" in low


# ── 1.2 computer_use: validação, confirmação, sigilo, UIA ────────────────────

def test_computer_use_coordinate_validation():
    assert computer_use._validate_norm(0, 1000) == (0.0, 1000.0)
    assert computer_use._validate_norm(-1, 500) is None
    assert computer_use._validate_norm(1001, 500) is None
    assert computer_use._validate_norm(float("nan"), 500) is None
    assert computer_use._validate_norm(float("inf"), 500) is None
    assert computer_use._validate_px(0, 0, 1920, 1080) is True
    assert computer_use._validate_px(1920, 10, 1920, 1080) is False
    assert computer_use._validate_px(10, -1, 1920, 1080) is False
    assert computer_use._validate_px(10, 10, 0, 0) is False


def test_computer_use_sensitive_classification():
    assert computer_use._is_sensitive("password field") is True
    assert computer_use._is_sensitive("campo de senha") is True
    assert computer_use._is_sensitive("Confirmar pagamento Pix") is True
    assert computer_use._is_sensitive("Excluir arquivo") is True
    assert computer_use._is_sensitive("Save button") is False


def test_computer_use_click_always_uses_forced_human_gate(monkeypatch):
    captured = {}

    def fake_request(key, title, detail, run, *, force=False):
        captured.update(key=key, title=title, detail=detail, force=force)
        return "[CONFIRMATION_PENDING] aguardando"

    monkeypatch.setitem(sys.modules, "pyautogui", type("P", (), {"FAILSAFE": True})())
    monkeypatch.setattr(confirm, "request", fake_request)
    monkeypatch.setattr(computer_use, "_capture", lambda: (b"PNGDATA", "image/png"))
    monkeypatch.setattr(computer_use, "_resolve",
                        lambda *a, **kw: {"x": 20, "y": 30, "label": "Save",
                                          "source": "vision", "crop_hash": "abc"})
    monkeypatch.setattr(computer_use, "_screen_size", lambda: (1920, 1080))
    res = computer_use.run({"action": "click", "target": "Save button"})
    assert "[CONFIRMATION_PENDING]" in res
    assert captured["force"] is True
    assert "Save" in captured["detail"]


def test_computer_use_never_echoes_typed_text(monkeypatch):
    secret = "SENHA_SUPER_SECRETA_987"
    captured = {}

    def fake_request(key, title, detail, run, *, force=False):
        captured["detail"] = detail
        return run()

    monkeypatch.setitem(sys.modules, "pyautogui", type("P", (), {"FAILSAFE": True})())
    monkeypatch.setattr(confirm, "request", fake_request)
    monkeypatch.setattr(computer_use, "_capture", lambda: (b"PNGDATA", "image/png"))
    monkeypatch.setattr(computer_use, "_resolve",
                        lambda *a, **kw: {"x": 20, "y": 30, "label": "Senha",
                                          "source": "vision", "crop_hash": "abc"})
    monkeypatch.setattr(computer_use, "_screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(computer_use, "_verify_before_action", lambda *a, **kw: None)
    monkeypatch.setattr(computer_use, "_after_action", lambda res: {"x": 20, "y": 30})
    monkeypatch.setattr(computer_use, "_do_type", lambda x, y, text: True)

    res = computer_use.run({"action": "type", "target": "Campo de senha", "text": secret})
    assert secret not in res
    assert secret not in captured["detail"]
    assert "status=unverified" in res
    assert f"typed_chars={len(secret)}" in res
    assert "text_echoed=false" in res


def test_computer_use_aborts_if_uia_element_changed(monkeypatch):
    from core import screen_uia
    monkeypatch.setattr(screen_uia, "verify_element", lambda eid, fresh=None: None)
    reason = computer_use._verify_before_action(
        {"source": "uia", "element_id": "uia-abc", "x": 5, "y": 5})
    assert reason and "changed" in reason


def test_computer_use_screenview_uses_uia_tree(monkeypatch):
    from core import screen_uia
    monkeypatch.setattr(screen_uia, "available", lambda: True)
    monkeypatch.setattr(screen_uia, "snapshot", lambda limit=600: [
        {"id": "uia-1", "name": "OK", "control_type": "Button",
         "rect": [0, 0, 50, 30], "center": [25, 15], "enabled": True, "visible": True,
         "index": 0}
    ])
    res = computer_use.run({"action": "screenview"})
    assert "status=done" in res
    assert "view=uia" in res
    assert "uia-1" in res


# ── 1.3 / 4 core.confirm e modo irrestrito ──────────────────────────────────

def test_confirm_force_cannot_be_bypassed_by_unrestricted_mode(monkeypatch):
    ran = []
    logs = []
    monkeypatch.setattr(confirm, "_show_cb", lambda t, d: None)
    monkeypatch.setattr(confirm, "_hide_cb", lambda: None)
    monkeypatch.setattr(confirm, "_log_cb", logs.append)
    monkeypatch.setattr(confirm, "unrestricted_active", lambda: True)
    out = confirm.request("test", "Title", "Detail", lambda: (ran.append(1), "DONE")[1],
                          force=True)
    assert ran == []
    assert "[CONFIRMATION_PENDING]" in out
    # Não-forçado ainda responde ao opt-in explícito, mas registra aviso visível.
    out2 = confirm.request("test2", "Title2", "Detail2", lambda: "DONE2")
    assert out2 == "DONE2"
    assert any("MODO IRRESTRITO" in line for line in logs)
    assert confirm.cancel_pending() is True


def test_disable_unrestricted_writes_false(monkeypatch):
    saved = []
    monkeypatch.setattr("memory.config_manager.save_unrestricted_mode", saved.append)
    monkeypatch.setattr(confirm, "_log_cb", lambda msg: None)
    assert confirm.disable_unrestricted() is True
    assert saved == [False]


# ── 4 Stop All ───────────────────────────────────────────────────────────────

def test_stop_all_invokes_registered_stoppers():
    stop_all.reset()
    calls = []
    stop_all.register("test_sensor", lambda: calls.append("sensor"))
    try:
        res = stop_all.request_stop("unit test")
        assert res["ok"] is True
        assert "test_sensor" in res["stopped"]
        assert calls == ["sensor"]
        assert stop_all.is_stopped() is True
        assert stop_all.last_reason() == "unit test"
    finally:
        stop_all.unregister("test_sensor")
        stop_all.reset()
    assert stop_all.is_stopped() is False


# ── 4 Dashboard remoto: CSRF/origin, auditoria sem segredos, Stop All ────────

def test_dashboard_csrf_and_stop_all(monkeypatch, capsys):
    pytest.importorskip("fastapi.testclient")
    from fastapi.testclient import TestClient
    from dashboard import server as srv_mod

    stop_all.reset()
    srv = srv_mod.DashboardServer()
    client = TestClient(srv.app, base_url="http://127.0.0.1:8000")
    tok = "test-token-not-secret"
    srv._tokens[tok] = time.time()
    srv._token_keys[tok] = "PAIRKEY"
    headers = {"Authorization": f"Bearer {tok}", "Origin": "http://127.0.0.1:8000"}

    # Cross-site origin é bloqueado mesmo com token válido.
    r = client.post("/api/command", json={"text": "olá"},
                    headers={**headers, "Origin": "https://evil.example"})
    assert r.status_code == 403

    # Same-origin funciona e não registra texto nem token no audit log.
    r = client.post("/api/command", json={"text": "SEGREDO_XYZ"},
                    headers=headers)
    assert r.status_code == 200
    logs = capsys.readouterr().out
    assert "remote_command" in logs
    assert "SEGREDO_XYZ" not in logs
    assert "PAIRKEY" not in logs
    assert tok not in logs

    r = client.post("/api/stop-all", headers=headers)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert stop_all.is_stopped() is True
    stop_all.reset()


def test_dashboard_serves_command_center_without_cache():
    pytest.importorskip("fastapi.testclient")
    from fastapi.testclient import TestClient
    from dashboard.server import DashboardServer

    server = DashboardServer()
    client = TestClient(server.app, base_url="http://127.0.0.1:8000")
    response = client.get("/")
    assert response.status_code == 200

    class _VisibleText(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_data(self, data):
            self.parts.append(data)

    visible_text = _VisibleText()
    visible_text.feed(response.text)
    assert "Command Center" in " ".join(" ".join(visible_text.parts).split())
    assert 'id="feed"' in response.text
    assert "Cache-Control" in response.headers
    assert "no-store" in response.headers["Cache-Control"]
    # The dashboard must report the transport separately from assistant activity.
    assert 'id="ws-state"' in response.text
    assert 'id="link-state-label"' in response.text
    assert "function setConnectionState(connected, detail)" in response.text
    assert "ws.onopen = () =>" in response.text
    assert "ws.onclose = () => setConnectionState(false" in response.text
    assert "AES-GCM ATIVO" in response.text
    assert "INDISPONÍVEL" in response.text
    # Assistant awake/sleeping status must never overwrite WebSocket transport state.
    assert "Do not derive transport connectivity from the assistant's active/sleeping pill." in response.text
    assert "if (ws && pill)" not in response.text
    assert "if (linkLabel && pill)" not in response.text
    assert "ws.onopen = () =>" in response.text
    assert "ws.onclose = () => setConnectionState(false" in response.text
