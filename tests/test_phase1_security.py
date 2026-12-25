"""Testes de regressão da Fase 1: credenciais, LAN/DNS, concorrência e monitor.

Nenhum teste abre câmera física, faz requisição externa ou toca nos arquivos
reais do usuário: configuração, chave, eventos e snapshots são isolados.
"""
import ast
import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import residential_vision as rv


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch, tmp_path):
    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setattr(rv, "CONFIG_DIR", cfg)
    monkeypatch.setattr(rv, "CONFIG_PATH", cfg / "residential_cameras.json")
    monkeypatch.setattr(rv, "KEY_PATH", cfg / ".residential_key")
    monkeypatch.setattr(rv, "EVENTS_PATH", cfg / "residential_events.json")
    monkeypatch.setattr(rv, "SNAPSHOT_DIR", tmp_path / "JarvisSecurity")
    monkeypatch.setattr(rv.ResidentialMonitor, "_shared_instance", None)
    yield
    rv.ResidentialMonitor.shared().stop()
    monkeypatch.setattr(rv.ResidentialMonitor, "_shared_instance", None)


def test_legacy_url_credentials_are_migrated_and_encrypted():
    legacy = {
        "version": 1,
        "cameras": [{
            "id": "old1", "name": "Portão", "kind": "rtsp",
            "host": "cam.local", "port": 554, "path": "/live",
            "url": "rtsp://admin:SuperSecret99@cam.local:554/live?token=AbC123&ch=01",
            "username": "", "password": "",
            "enabled": False, "detect_motion": True, "detect_person": True,
            "cooldown_s": 30, "allowed_subnets": ["192.168.0.0/16"],
        }],
    }
    rv.CONFIG_PATH.write_text(json.dumps(legacy), encoding="utf-8")
    safe = rv.load_cameras()[0]
    assert "@" not in safe["url"]
    assert "SuperSecret99" not in safe["url"]
    assert "AbC123" not in safe["url"]
    assert "ch=01" in safe["url"]

    public = rv.public_cameras()
    assert len(public) == 1

    cam = rv.load_cameras(include_secrets=True)[0]
    assert cam["password"] == "SuperSecret99"
    assert cam["username"] == "admin"

    raw = rv.CONFIG_PATH.read_text(encoding="utf-8")
    assert "SuperSecret99" not in raw
    assert "AbC123" not in raw
    assert "password_enc" in raw
    assert "url_enc" in raw
    assert "cam.local" not in raw or "rtsp://admin" not in raw

    public = rv.public_cameras()[0]
    for secret_key in ("password", "password_enc", "url", "url_enc"):
        assert secret_key not in public
    url = rv.camera_url(cam)
    assert "admin:SuperSecret99@" in url
    assert "token=AbC123" in url
    assert "ch=01" in url


def test_add_camera_strips_url_credentials_and_pins_ip():
    added = rv.add_camera(
        name="Garagem", kind="rtsp", url="rtsp://user:P@ss!@192.168.1.60:554/live",
        username="user", password="P@ss!",
    )
    assert added["host"] == "192.168.1.60"
    raw = rv.CONFIG_PATH.read_text(encoding="utf-8")
    assert "P@ss!" not in raw
    assert "password_enc" in raw
    assert "rtsp://user:" not in raw
    from urllib.parse import unquote
    full = rv.load_cameras(include_secrets=True)[0]
    assert unquote(rv.camera_url(full)).startswith("rtsp://user:P@ss!@192.168.1.60")


def test_ipv6_mapped_and_special_addresses_are_normalized_or_blocked():
    assert rv.validate_target("rtsp://admin:pw@[::ffff:192.168.1.10]:554/stream") == "192.168.1.10"
    assert rv.validate_target("::1") == "::1"
    for bad in ("::ffff:169.254.169.254", "::ffff:8.8.8.8", "169.254.169.254",
                "169.254.10.2", "0.0.0.0", "::", "fe80::1", "8.8.8.8",
                "[64:ff9b::808:808]"):
        assert not rv.is_lan_address(bad), bad
        with pytest.raises(rv.SecurityError):
            rv.validate_target(bad)
    # CIDR customizado nunca libera metadados ou endereços não especificados.
    assert not rv.is_lan_address("169.254.169.254", ["0.0.0.0/0"])
    assert not rv.is_lan_address("0.0.0.0", ["0.0.0.0/0"])
    assert not rv.is_lan_address("::ffff:169.254.169.254", ["::/0"])


def test_dns_rebinding_is_pinned_before_open(monkeypatch):
    import socket
    import cv2

    calls = []
    resolutions = [("192.168.1.10",), ("8.8.8.8",)]

    def getaddrinfo(host, port, **kw):
        calls.append(host)
        addr = resolutions[min(len(calls) - 1, len(resolutions) - 1)]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr[0], port or 0))]

    class FakeCap:
        def __init__(self, url, *a):
            self.url = url
        def isOpened(self):
            return True
        def release(self):
            pass

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(cv2, "VideoCapture", FakeCap)

    pinned = rv.validate_target("http://cam.local/stream", ["192.168.0.0/16"])
    assert pinned == "192.168.1.10"
    # Uma nova resolução do hostname (rebinding para IP público) é recusada.
    with pytest.raises(rv.SecurityError):
        rv._open_capture("http://cam.local/stream", allowed_subnets=["192.168.0.0/16"])
    # A URL pinada usa o IP validado e não consulta DNS novamente.
    pinned_url = rv._replace_host("http://cam.local/stream", pinned)
    cap = rv._open_capture(pinned_url, allowed_subnets=["192.168.0.0/16"])
    assert "192.168.1.10" in cap.url
    assert "cam.local" not in cap.url
    assert calls == ["cam.local", "cam.local"], "pinned URL must skip DNS"


def test_snapshot_and_preview_paths_validate_lan(monkeypatch):
    opened = []

    def forbid_open(*a, **kw):
        opened.append(True)
        raise AssertionError("public target must never be opened")

    monkeypatch.setattr(rv, "_open_capture", forbid_open)
    bad = {"id": "x", "host": "8.8.8.8", "url": "rtsp://admin:pw@8.8.8.8/stream"}
    with pytest.raises(rv.SecurityError):
        rv.capture_snapshot(bad)
    assert not opened

    class FakeCap:
        def isOpened(self): return True
        def read(self): return False, None
        def release(self): pass

    monkeypatch.setattr(rv, "_open_capture", lambda *a, **kw: FakeCap())
    good = {"id": "ok", "host": "192.168.1.10",
            "url": "rtsp://admin:pw@192.168.1.10/stream"}
    _, res = rv.capture_snapshot(good, save=False)
    assert not res["ok"]  # abriu, mas sem imagem
    assert "Sem imagem" in res["error"]


def test_snapshot_filenames_are_unique_in_same_second(monkeypatch):
    import cv2
    import numpy as np

    frame = np.full((120, 160, 3), 60, dtype=np.uint8)

    class FakeCap:
        def isOpened(self): return True
        def read(self): return True, frame
        def release(self): pass

    monkeypatch.setattr(rv, "_open_capture", lambda *a, **kw: FakeCap())
    cam = {"id": "cam1", "host": "192.168.1.10",
           "url": "rtsp://admin:pw@192.168.1.10/stream"}
    _, a = rv.capture_snapshot(cam)
    _, b = rv.capture_snapshot(cam)
    assert a["ok"] and b["ok"]
    assert a["path"] != b["path"]
    assert Path(a["path"]).exists() and Path(b["path"]).exists()


def test_event_history_is_newest_first_and_secret_free():
    for i in range(3):
        rv.record_event({"camera_id": "c1", "camera_name": "Portão",
                         "kind": "motion", "detail": i, "ts": 1000 + i,
                         "password": "SuperSecret", "url": "rtsp://a:b@1.2.3.4"})
    events = rv.load_events(limit=3)
    assert [e["detail"] for e in events] == [2, 1, 0]
    raw = rv.EVENTS_PATH.read_text(encoding="utf-8")
    assert "SuperSecret" not in raw
    assert "rtsp://a:b@" not in raw


def test_concurrent_atomic_json_writes_do_not_collide():
    errors = []

    def worker(i):
        try:
            for j in range(10):
                rv._atomic_json(rv.EVENTS_PATH, {"version": 2, "events": [{"i": i * 10 + j}]})
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert not errors
    assert list(rv.EVENTS_PATH.parent.glob("*.tmp")) == []
    assert "events" in json.loads(rv.EVENTS_PATH.read_text(encoding="utf-8"))


def test_redact_and_sanitize_hide_tool_arguments():
    args = {"action": "add", "password": "SuperSecret99",
            "url": "rtsp://admin:SuperSecret99@192.168.1.10/live?token=XYZ",
            "nested": [{"api_key": "KEY123"}]}
    safe = rv.sanitize(args)
    dumped = json.dumps(safe)
    for secret in ("SuperSecret99", "XYZ", "KEY123", "admin"):
        assert secret not in dumped
    assert "SuperSecret99" not in rv.redact(str(args))

    main_src = (ROOT / "main.py").read_text(encoding="utf-8", errors="replace")
    assert "self._tool_log_safe(args)" in main_src
    assert "self._tool_log_safe(value)" in main_src
    assert "self._tool_log_safe(result)" in main_src
    assert 'print(f"[JARVIS] 🔧 {name}  {args}")' not in main_src


def test_shared_monitor_and_backoff_offline(monkeypatch):
    cam = rv.add_camera(name="Offline", kind="rtsp", host="192.168.1.99",
                        url="rtsp://admin:pw@192.168.1.99/stream", enabled=True)
    attempts = []

    def fail_open(url, *a, **kw):
        attempts.append(url)
        raise OSError("offline")

    monkeypatch.setattr(rv, "_open_capture", fail_open)

    from plugins import residential_vision as plugin
    mon = rv.ResidentialMonitor.shared(interval=0.2)
    assert plugin._monitor() is mon
    mon.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not mon.camera_status():
            time.sleep(0.05)
        time.sleep(0.4)
        status = mon.camera_status()[cam["id"]]
    finally:
        mon.stop()

    assert status["state"] == "offline"
    assert status["retry_in"] >= 4.0
    # Backoff exponencial: uma única tentativa durante a janela de espera.
    assert len(attempts) == 1
    assert "192.168.1.99" in attempts[0]
    assert not mon.running


def test_per_camera_watch_and_plugin_no_silent_fallback():
    a = rv.add_camera(name="A", kind="ip", host="192.168.1.10")
    b = rv.add_camera(name="B", kind="ip", host="192.168.1.11")
    from plugins import residential_vision as plugin

    assert plugin.run({"action": "start_watch", "camera_id": "inexistente"}) \
        .startswith("Câmera não encontrada")
    assert not any(c["enabled"] for c in rv.public_cameras())

    assert "1 câmera(s)" in plugin.run({"action": "start_watch", "camera_id": a["id"]})
    states = {c["id"]: c["enabled"] for c in rv.public_cameras()}
    assert states[a["id"]] is True and states[b["id"]] is False

    stopped = plugin.run({"action": "stop_watch", "camera_id": a["id"]})
    assert "desligada" in stopped or "1 câmera(s)" in stopped
    assert not any(c["enabled"] for c in rv.public_cameras())
    assert not rv.ResidentialMonitor.shared().running


def test_dpapi_decrypt_signature_and_secure_config_concurrency(monkeypatch, tmp_path):
    from core import secure_config as sc
    src = (ROOT / "core" / "secure_config.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_dpapi_decrypt")
    call = next(n for n in ast.walk(fn)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "CryptUnprotectData")
    assert len(call.args) == 7, "CryptUnprotectData expects exactly 7 arguments"
    assert "tempfile.mkstemp" in src

    cfg = tmp_path / "config"
    cfg.mkdir(exist_ok=True)
    monkeypatch.setattr(sc, "CONFIG_DIR", cfg)
    monkeypatch.setattr(sc, "KEY_PATH", cfg / ".jarvis_key")
    monkeypatch.setattr(sc, "DEFAULT_CONFIG_FILE", cfg / "api_keys.json")
    monkeypatch.setattr(sc, "BACKUP_DIR", cfg / "backups")
    # Adapted in the LVI+LVIII merge (docs/MERGE-LVI-LVIII.md): no-path
    # write_config delegates to LVIII's config_manager store, so point that
    # at the temp config too - otherwise the writers below would touch the
    # real api_keys.json.
    import memory.config_manager as cm
    monkeypatch.setattr(cm, "CONFIG_DIR", cfg)
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg / "api_keys.json")
    errors = []

    def writer(i):
        try:
            for j in range(5):
                sc.write_config({"k": f"{i}-{j}"})
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert not errors
    # Merged design: the default store is LVIII's plain JSON (read directly
    # by ~15 modules), so it is not an envelope - the encrypted envelope is
    # the explicit-path behaviour covered in test_secure_config.py. What this
    # test still guarantees: concurrent writers never error and the store
    # stays readable.
    assert (cfg / "api_keys.json").exists()
    assert isinstance(sc.read_config(), dict)
    assert isinstance(cm.load_api_keys(), dict)


def test_dependencies_and_release_pipeline_are_aligned():
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    # LVIII raised the cap to <7 for mediapipe (see requirements.txt comment);
    # the security intent of the original pin - contrib only, never the plain
    # opencv-python wheel beside it - is the assert below.
    assert "opencv-contrib-python>=4.8,<7" in reqs
    assert "\nopencv-python" not in reqs
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "python scripts/build_nuitka.py" in release
    assert "ISCC.exe" in release
    assert "dist_nuitka\\Mark-LVI.exe" in release
    assert "pyinstaller" not in release.lower()
