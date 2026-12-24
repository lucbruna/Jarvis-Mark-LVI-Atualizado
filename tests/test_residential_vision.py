"""Testes do módulo independente de Visão e Segurança Residencial.

Nenhum teste abre câmera real nem faz requisição externa: usam frames
sintéticos e diretórios temporários para configuração, chave e eventos.
"""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import residential_vision as rv


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch, tmp_path):
    """Nunca toca nas câmeras, chaves ou eventos reais do usuário."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setattr(rv, "CONFIG_DIR", cfg)
    monkeypatch.setattr(rv, "CONFIG_PATH", cfg / "residential_cameras.json")
    monkeypatch.setattr(rv, "KEY_PATH", cfg / ".residential_key")
    monkeypatch.setattr(rv, "EVENTS_PATH", cfg / "residential_events.json")
    monkeypatch.setattr(rv, "SNAPSHOT_DIR", tmp_path / "JarvisSecurity")


def test_lan_only_policy():
    assert rv.is_lan_address("192.168.1.50")
    assert rv.is_lan_address("10.0.0.4")
    assert rv.is_lan_address("127.0.0.1")
    assert not rv.is_lan_address("8.8.8.8")
    assert not rv.is_lan_address("169.254.169.254")
    assert not rv.is_lan_address("100.100.100.200")
    assert not rv.is_lan_address("")
    assert not rv.is_lan_address("192.168.1.1/24")
    assert rv.is_lan_address("192.168.10.5", ["192.168.10.0/24"])
    assert not rv.is_lan_address("192.168.1.5", ["192.168.10.0/24"])


def test_validate_target_blocks_public_and_bad_schemes():
    assert rv.validate_target("rtsp://admin:pw@192.168.1.10:554/stream") == "192.168.1.10"
    with pytest.raises(rv.SecurityError):
        rv.validate_target("rtsp://admin:pw@8.8.8.8/stream")
    with pytest.raises(rv.SecurityError):
        rv.validate_target("ftp://192.168.1.10/stream")
    with pytest.raises(rv.SecurityError):
        rv.validate_target("")


def test_redact_hides_password_and_url_credentials():
    text = "rtsp://admin:SuperSecret99@192.168.1.10:554/stream failed"
    assert "SuperSecret99" not in rv.redact(text)
    assert "***@192.168.1.10" in rv.redact(text)
    assert "SuperSecret99" not in rv.redact("token=SuperSecret99", ["SuperSecret99"])


def test_redact_hides_stream_path_and_query_tokens():
    text = ("rtsp://admin:SuperSecret99@192.168.1.10:554/live/CH01"
            "?token=private-token&user=admin failed")
    safe = rv.redact(text)
    assert "SuperSecret99" not in safe
    assert "private-token" not in safe
    assert "CH01" not in safe
    assert "192.168.1.10:554/<stream>" in safe


def test_validate_target_rejects_control_characters_and_rtsps():
    assert rv.validate_target("rtsps://admin:pw@192.168.1.10/stream") == "192.168.1.10"
    with pytest.raises(rv.SecurityError):
        rv.validate_target("rtsp://192.168.1.10/stream\r\nX-Injected: 1")
    with pytest.raises(rv.SecurityError):
        rv.add_camera(name="Bad", kind="rtsp", url="rtsp://192.168.1.10/stream\x00")


def test_open_capture_passes_opencv_timeouts(monkeypatch):
    import cv2
    calls = []

    class FakeCap:
        def isOpened(self):
            return True
        def release(self):
            pass

    def fake_video_capture(url, *args):
        calls.append((url, args))
        return FakeCap()

    monkeypatch.setattr(cv2, "VideoCapture", fake_video_capture)
    cap = rv._open_capture("rtsp://admin:pw@192.168.1.10/stream", 1500, 2500)
    assert cap.isOpened()
    assert calls, "expected an OpenCV capture call"
    _, args = calls[-1]
    params = args[1] if len(args) >= 2 else []
    assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in params
    assert 1500 in params
    assert 2500 in params


def test_onvif_probe_matches_parsing():
    xml = (
        '<Envelope xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
        '<Body><d:ProbeMatches><d:ProbeMatch>'
        '<d:XAddrs>http://192.168.1.77/onvif/device_service '
        'http://8.8.8.8/onvif/device_service</d:XAddrs>'
        '</d:ProbeMatch></d:ProbeMatches></Body></Envelope>'
    )
    found = rv.parse_probe_matches(xml)
    assert len(found) == 1
    assert found[0]["host"] == "192.168.1.77"
    assert rv.parse_probe_matches("<not-xml") == []


def test_encrypted_config_roundtrip_and_public_view():
    added = rv.add_camera(name="Portão", kind="ip", host="192.168.1.50",
                          username="admin", password="MinhaSenha@123")
    cid = added["id"]
    assert "password" not in added

    raw = rv.CONFIG_PATH.read_text(encoding="utf-8")
    assert "MinhaSenha@123" not in raw
    assert "password_enc" in raw

    loaded = rv.load_cameras(include_secrets=True)
    assert loaded[0]["password"] == "MinhaSenha@123"
    public = rv.public_cameras()
    assert "password" not in public[0]
    assert "password_enc" not in public[0]

    updated = rv.update_camera(cid, name="Portão Principal", enabled="false")
    assert updated["name"] == "Portão Principal"
    assert updated["enabled"] is False
    assert rv.load_cameras(include_secrets=True)[0]["password"] == "MinhaSenha@123"
    assert rv.remove_camera(cid)
    assert rv.load_cameras() == []


def test_camera_url_embeds_credentials_only_in_memory():
    rv.add_camera(name="Garagem", kind="rtsp", host="192.168.1.60",
                  path="/stream", username="admin", password="Secreto!42")
    cam = rv.load_cameras(include_secrets=True)[0]
    url = rv.camera_url(cam)
    assert "admin:" in url and "@192.168.1.60" in url
    assert "Secreto" not in json.dumps(rv.public_cameras())


def test_test_camera_rejects_public_ip_before_connecting():
    with pytest.raises(rv.SecurityError):
        rv.test_camera({"host": "8.8.8.8", "url": "rtsp://admin:pw@8.8.8.8/stream"})


def test_detector_emits_motion_once_per_cooldown():
    import numpy as np
    detector = rv.EventDetector()
    cam = {"id": "c1", "name": "Portão", "detect_motion": True,
           "detect_person": False, "cooldown_s": 30}
    blank = np.full((240, 320, 3), 20, dtype=np.uint8)
    for _ in range(4):
        assert detector.analyze(cam, blank) == []   # establishes background
    bright = np.full((240, 320, 3), 240, dtype=np.uint8)
    first = detector.analyze(cam, bright)
    assert len(first) == 1 and first[0]["kind"] == "motion"
    assert detector.analyze(cam, bright) == []  # dedupe/cooldown

    rv.record_event(first[0])
    events = rv.load_events()
    assert events[0]["kind"] == "motion"
    assert events[0]["camera_name"] == "Portão"


def test_hardware_info_is_cpu_first():
    info = rv.hardware_info()
    assert isinstance(info, dict)
    assert "backend" in info
    assert "opencv" in info


def test_plugin_contract_and_safe_status():
    from core.plugin_loader import discover_plugins
    reg = discover_plugins(ROOT / "plugins", set(), logger=lambda *a: None)
    rec = next((r for r in reg._all_records if r.name == "residential_vision"), None)
    assert rec is not None and rec.valid, getattr(rec, "error", "missing")

    from plugins import residential_vision as plugin
    out = plugin.run({"action": "status"})
    assert "DESLIGADA" in out
    assert "8.8.8.8" not in out
    bad = plugin.run({"action": "add", "name": "Public", "kind": "rtsp",
                      "url": "rtsp://admin:SuperSecret@8.8.8.8/stream",
                      "password": "SuperSecret"})
    assert "bloqueado" in bad.lower()
    assert "SuperSecret" not in bad


def test_ui_exposes_opt_in_panel():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert "class ResidentialVisionOverlay(_HudOverlay)" in ui_src
    assert "Ctrl+Shift+C" in ui_src
    assert "_open_residential_vision" in ui_src


def test_ip_preview_invalidates_frames_when_camera_or_visibility_changes():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    start = ui_src.index("class ResidentialVisionOverlay(_HudOverlay)")
    end = ui_src.index("\ndef rv_safe(", start)
    body = ui_src[start:end]
    assert "self._preview_generation = 0" in body
    assert "self._preview_generation += 1" in body
    assert "generation = self._preview_generation" in body
    assert "generation != self._preview_generation" in body
    assert "if generation == self._preview_generation and self._preview_on:" in body


def test_ip_preview_serializes_ffmpeg_read_and_capture_release():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    start = ui_src.index("    def _release_cap(self):", ui_src.index("class ResidentialVisionOverlay"))
    end = ui_src.index("    def _show_preview(", start)
    body = ui_src[start:end]
    assert "with self._cap_lock:" in body
    assert "cap.read()" in body
    assert "self._cap_lock" in body
    assert "old.release()" in body
    assert "cap.release()" in body
    overlay = ui_src[ui_src.index("class ResidentialVisionOverlay(_HudOverlay)"):ui_src.index("\ndef rv_safe(")]
    toggle = overlay[overlay.index("    def _toggle_preview("):overlay.index("    def _release_cap(")]
    hide = overlay[overlay.index("    def hideEvent("):]
    assert "self._preview_generation += 1" in toggle
    assert "self._preview_generation += 1" in hide


def test_network_capture_never_falls_back_to_unbounded_open(monkeypatch):
    import cv2
    calls = []

    def reject_timeout_overload(*args):
        calls.append(args)
        raise TypeError("timeout overload unsupported")

    monkeypatch.setattr(cv2, "VideoCapture", reject_timeout_overload)
    with pytest.raises(RuntimeError, match="não aceitou timeouts"):
        rv._open_capture("rtsp://admin:pw@192.168.1.10/stream", 1200, 1200)
    assert len(calls) == 1
    assert len(calls[0]) == 3


def test_network_capture_fails_closed_when_timeout_properties_are_missing(monkeypatch):
    import cv2
    monkeypatch.setattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None, raising=False)
    monkeypatch.setattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None, raising=False)
    calls = []
    monkeypatch.setattr(cv2, "VideoCapture", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match="não oferece propriedades de timeout"):
        rv._open_capture("rtsp://admin:pw@192.168.1.10/stream", 1200, 1200)
    assert calls == []


def test_monitor_start_stop_are_serialized_and_never_restart_live_thread():
    source = (ROOT / "core" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    assert "self._lifecycle_lock = threading.Lock()" in source
    start = source.index("    def start(self) -> bool:")
    stop = source.index("    def stop(self) -> None:", start)
    start_body = source[start:stop]
    stop_end = source.index("    @staticmethod\n    def _release_entry", stop)
    stop_body = source[stop:stop_end]
    assert "with self._lifecycle_lock:" in start_body
    assert "th.join(timeout=8.0)" in start_body
    assert "if th and th.is_alive():" in start_body
    assert "with self._lifecycle_lock:" in stop_body
    assert "th.join(timeout=8.0)" in stop_body


def test_monitor_status_writes_use_same_lock_as_status_snapshot():
    source = (ROOT / "core" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    loop = source[source.index("    def _loop(self) -> None:"):]
    assert loop.count("with self._captures_lock:") >= 5
    assert "with self._captures_lock:\n                            self._status[cid]" in loop
    assert "with self._captures_lock:\n                        self._status[cid]" in loop



def test_monitor_start_reports_failure_instead_of_silent_success():
    source = (ROOT / "core" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    start = source.index("    def start(self) -> bool:")
    stop = source.index("    def stop(self) -> None:", start)
    body = source[start:stop]
    assert "return True" in body
    assert "return False" in body
    assert "return self._thread.is_alive()" in body


def test_camera_ui_and_plugin_rollback_enabled_state_when_start_fails():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    plugin_src = (ROOT / "plugins" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    assert "if not mon.start():" in ui_src
    assert "newly_enabled = rv.newly_enabled_camera_ids(cams, target)" in ui_src
    assert "for camera_id in newly_enabled:" in ui_src
    assert "rv.set_monitoring(camera_id, False)" in ui_src
    assert "if not monitor.start():" in plugin_src
    assert "newly_enabled = rv.newly_enabled_camera_ids(cams, target)" in plugin_src
    assert "for camera_id in newly_enabled:" in plugin_src
    assert "rv.set_monitoring(camera_id, False)" in plugin_src



def test_monitor_start_returns_false_when_previous_thread_ignores_stop(monkeypatch):
    created = []

    class StuckThread:
        def __init__(self, *args, **kwargs):
            created.append(self)
            self.alive = False

        def is_alive(self):
            return self.alive

        def join(self, timeout=None):
            # Simula backend de câmera que continua bloqueado mesmo após stop.
            return None

        def start(self):
            self.alive = True

    monitor = rv.ResidentialMonitor()
    previous = StuckThread()
    previous.alive = True
    monitor._thread = previous
    monitor._stop.set()
    monkeypatch.setattr(rv.threading, "Thread", StuckThread)

    assert monitor.start() is False
    assert previous.is_alive()
    assert created == [previous]  # não cria uma segunda thread concorrente



def test_newly_enabled_camera_ids_preserves_previously_enabled_cameras():
    cameras = [
        {"id": "front", "enabled": True},
        {"id": "garage", "enabled": False},
        {"id": "yard", "enabled": False},
    ]
    assert rv.newly_enabled_camera_ids(cameras) == ["garage", "yard"]
    assert rv.newly_enabled_camera_ids(cameras, "yard") == ["yard"]
    assert rv.newly_enabled_camera_ids(cameras, "front") == []



def test_residential_overlay_exposes_live_security_telemetry_metrics():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert 'self._metric_total = _metric("DISPOSITIVOS")' in ui_src
    assert 'self._metric_online = _metric("ONLINE")' in ui_src
    assert 'self._metric_alerts = _metric("EVENTOS")' in ui_src
    assert 'self._metric_mode = _metric("SISTEMA")' in ui_src
    assert 'self._metric_online.setText(str(online_count).zfill(2))' in ui_src
    assert 'self._metric_mode.setText("ARMADO" if watch else "STANDBY")' in ui_src



def test_security_radar_uses_logical_positions_and_live_camera_status():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert "class SecurityRadar(QWidget):" in ui_src
    assert "def set_devices(self, cameras, status, selected_id=\"\"):" in ui_src
    assert "self._radar.set_devices(cams, status, self._selected_id)" in ui_src
    assert "POSIÇÕES LÓGICAS" in ui_src
    assert 'state == "online"' in ui_src
    assert 'state == "offline"' in ui_src



def test_security_event_is_forwarded_to_qt_thread_and_highlights_camera():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert "_event_received = pyqtSignal(object)" in ui_src
    assert "self._event_received.connect(self._handle_security_event)" in ui_src
    assert "self._event_received.emit(safe_event)" in ui_src
    assert "def _handle_security_event(self, event: dict):" in ui_src
    assert "self._selected_id = camera_id" in ui_src
    assert 'self._set_status(f"{level} · {camera_name} · {label}")' in ui_src
    assert 'self._alert_banner.setText(' in ui_src



def test_security_alert_banner_survives_periodic_refresh_and_expires():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    start = ui_src.index("class ResidentialVisionOverlay(_HudOverlay)")
    end = ui_src.index("\ndef rv_safe(", start)
    body = ui_src[start:end]
    assert 'self._alert_banner = QLabel()' in body
    assert 'self._alert_banner.hide()' in body
    assert 'self._alert_timer.setSingleShot(True)' in body
    assert 'self._alert_timer.timeout.connect(self._clear_security_alert)' in body
    assert 'def _clear_security_alert(self) -> None:' in body
    assert 'self._alert_timer.start(12000)' in body
    # O refresh de 2s recompõe os eventos, mas não toca no banner destacado.
    refresh = body[body.index('    def _refresh(self) -> None:'):body.index('    def _on_pick(')]
    assert '_alert_banner.hide()' not in refresh



def test_residential_event_labels_only_known_detector_and_monitor_kinds():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert '"person": ("PESSOA DETECTADA", "CRÍTICO", C.RED)' in ui_src
    assert '"motion": ("MOVIMENTO DETECTADO", "ATENÇÃO", C.ACC)' in ui_src
    assert '"connection_lost": ("CÂMERA DESCONECTADA", "AVISO", C.RED)' in ui_src
    assert '"connection_restored": ("CONEXÃO RESTABELECIDA", "INFO", C.GREEN)' in ui_src
    assert '"persistence_error": ("FALHA NO HISTÓRICO", "AVISO", C.RED)' in ui_src
    assert 'label, level, color = self._event_presentation(kind)' in ui_src
    assert 'self._alert_banner.setStyleSheet(' in ui_src


def test_residential_incident_history_is_rendered_from_persisted_events():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert 'events = rv.load_events(limit=12)' in ui_src
    assert 'history.append(' in ui_src
    assert 'self._events.setPlainText("\\n".join(history) or' in ui_src



def test_monitor_exposes_detached_preview_from_existing_camera_capture():
    monitor = rv.ResidentialMonitor()
    class Frame:
        def __init__(self, value):
            self.value = value
        def copy(self):
            return Frame(self.value)
    original = Frame(7)
    monitor._latest_frames["front"] = original
    result = monitor.latest_frame("front")
    assert result is not original
    assert result.value == 7
    assert monitor.latest_frame("missing") is None


def test_voice_start_watch_restarts_monitor_when_camera_already_enabled(monkeypatch):
    from plugins import residential_vision as plugin

    cameras = [{"id": "front", "name": "Portão", "kind": "rtsp",
                "host": "192.168.1.50", "enabled": True}]
    class FakeMonitor:
        running = False
        def __init__(self):
            self.start_calls = 0
        def start(self):
            self.start_calls += 1
            self.running = True
            return True

    monitor = FakeMonitor()
    monkeypatch.setattr(rv, "public_cameras", lambda: [dict(c) for c in cameras])
    monkeypatch.setattr(rv, "newly_enabled_camera_ids", lambda cams, target: [])
    monkeypatch.setattr(rv, "set_monitoring", lambda target, enabled: 0)
    monkeypatch.setattr(plugin, "_monitor", lambda: monitor)
    monkeypatch.setattr(plugin, "_ensure_listener", lambda player=None: None)

    result = plugin.run({"action": "start_watch", "camera_id": "front"})

    assert "ativa em 1 câmera" in result
    assert monitor.start_calls == 1
    assert monitor.running is True


def test_voice_start_watch_failure_preserves_previously_enabled_camera(monkeypatch):
    from plugins import residential_vision as plugin

    cameras = [{"id": "front", "name": "Portão", "kind": "rtsp",
                "host": "192.168.1.50", "enabled": True}]
    changes = []
    class FakeMonitor:
        def start(self):
            return False

    monkeypatch.setattr(rv, "public_cameras", lambda: [dict(c) for c in cameras])
    monkeypatch.setattr(rv, "newly_enabled_camera_ids", lambda cams, target: [])
    monkeypatch.setattr(rv, "set_monitoring",
                        lambda target, enabled: changes.append((target, enabled)) or 0)
    monkeypatch.setattr(plugin, "_monitor", lambda: FakeMonitor())
    monkeypatch.setattr(plugin, "_ensure_listener", lambda player=None: None)

    result = plugin.run({"action": "start_watch", "camera_id": "front"})

    assert "Não foi possível iniciar" in result
    assert changes == [("front", True)]  # não desarma câmera preexistente

def test_onvif_discovery_timeout_is_bounded(monkeypatch):
    import socket

    calls = []

    class FakeSocket:
        def setsockopt(self, *args):
            pass
        def settimeout(self, value):
            calls.append(value)
        def sendto(self, *args):
            pass
        def recvfrom(self, size):
            raise socket.timeout()
        def close(self):
            pass

    monkeypatch.setattr(rv.socket, "socket", lambda *args: FakeSocket())
    assert rv.discover_onvif(timeout=999999) == []
    assert calls == [5.0]


def test_camera_timeout_normalization_handles_invalid_values():
    assert rv._bounded_timeout(float("nan"), default=3.0) == 3.0
    assert rv._bounded_timeout(float("inf"), default=3.0) == 3.0
    assert rv._bounded_timeout(-100, minimum=0.25, maximum=60.0) == 0.25
    assert rv._bounded_timeout(999999, minimum=0.25, maximum=60.0) == 60.0

def test_onvif_camera_uses_rtsp_video_url_not_management_endpoint():
    cam = rv.add_camera(
        name="Câmera ONVIF", kind="onvif", host="192.168.1.77",
        port=554, path="/stream",
    )
    full = rv.load_cameras(include_secrets=True)[0]
    url = rv.camera_url(full)
    assert url == "rtsp://192.168.1.77:554/stream"
    assert "/onvif/device_service" not in url


def test_onvif_discovery_ui_fills_host_not_soap_management_url():
    ui_src = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    start = ui_src.index("    def _on_fill_host(self, host: str):")
    end = ui_src.index("    def _toggle_watch(self):", start)
    body = ui_src[start:end]
    assert 'self._fill_host.emit(found[0]["host"])' in body
    assert 'self._fill_host.emit(found[0]["onvif_url"])' not in body
    assert "é de gerenciamento, não de vídeo" in body
    assert "O teste usará RTSP padrão" in body

def test_camera_module_has_no_shadowed_capture_implementations():
    source = (ROOT / "core" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    assert len([line for line in source.splitlines()
                if line.startswith("def _open_capture(")]) == 1
    assert len([line for line in source.splitlines()
                if line.startswith("def test_camera(")]) == 1
    assert len([line for line in source.splitlines()
                if line.startswith("class ResidentialMonitor:")]) == 1
    assert len([line for line in source.splitlines()
                if line.startswith("def discover_onvif(")]) == 1
    active_test = source[source.index("def test_camera("):
                         source.index("\ndef capture_snapshot(", source.index("def test_camera("))]
    assert "_bounded_timeout(timeout" in active_test


def test_open_capture_normalizes_non_finite_timeout_values(monkeypatch):
    import types

    calls = []
    class FakeCapture:
        def isOpened(self):
            return False
        def release(self):
            pass

    fake_cv2 = types.SimpleNamespace(
        CAP_MSMF=1400, CAP_DSHOW=700, CAP_PROP_OPEN_TIMEOUT_MSEC=53,
        CAP_PROP_READ_TIMEOUT_MSEC=54, CAP_FFMPEG=1900,
        VideoCapture=lambda *args: (calls.append(args) or FakeCapture()),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    monkeypatch.setattr(rv, "validate_target", lambda url, allowed=(): "192.168.1.10")
    monkeypatch.setattr(rv, "_replace_host", lambda url, host: url)
    cap = rv._open_capture(
        "rtsp://192.168.1.10/stream", float("inf"), float("nan"))
    assert isinstance(cap, FakeCapture)
    assert calls
    assert calls[0][2][1] == 5000
    assert calls[0][2][3] == 5000

def test_onvif_media_resolves_rtsp_uri_without_embedded_credentials(monkeypatch):
    import xml.etree.ElementTree as ET

    calls = []
    def fake_soap(endpoint, action, body_xml, username="", password="", timeout=4.0):
        calls.append((endpoint, action, body_xml, username, password, timeout))
        if action.endswith("GetCapabilities"):
            return ET.fromstring(
                '<Envelope><Body><Capabilities><Media>'
                '<XAddr>http://192.168.1.50/onvif/media</XAddr>'
                '</Media></Capabilities></Body></Envelope>')
        if action.endswith("GetProfiles"):
            return ET.fromstring(
                '<Envelope><Body><Profiles token="profile_1"/></Body></Envelope>')
        if action.endswith("GetStreamUri"):
            return ET.fromstring(
                '<Envelope><Body><Uri>rtsp://admin:secret@192.168.1.50:554/live</Uri>'
                '</Body></Envelope>')
        raise AssertionError(action)

    monkeypatch.setattr(rv, "_onvif_soap", fake_soap)
    result = rv.get_onvif_stream_uri(
        "192.168.1.50", "admin", "secret", timeout=3.0)
    assert result["ok"] is True
    assert result["url"] == "rtsp://192.168.1.50:554/live"
    assert "secret" not in result["url"]
    assert len(calls) == 3
    assert all(call[3] == "admin" and call[4] == "secret" for call in calls)
    assert "profile_1" in calls[-1][2]


def test_onvif_media_rejects_service_endpoint_on_different_host(monkeypatch):
    import xml.etree.ElementTree as ET

    def fake_soap(endpoint, action, body_xml, username="", password="", timeout=4.0):
        return ET.fromstring(
            '<Envelope><Body><Capabilities><Media>'
            '<XAddr>http://192.168.1.99/onvif/media</XAddr>'
            '</Media></Capabilities></Body></Envelope>')

    monkeypatch.setattr(rv, "_onvif_soap", fake_soap)
    result = rv.get_onvif_stream_uri("192.168.1.50")
    assert result["ok"] is False
    assert "outro dispositivo" in result["error"]


def test_onvif_media_returns_safe_error_without_credentials(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("authentication failed: secret-password")
    monkeypatch.setattr(rv, "_onvif_soap", fail)
    result = rv.get_onvif_stream_uri(
        "192.168.1.50", "admin", "secret-password")
    assert result["ok"] is False
    assert "secret-password" not in result["error"]

def test_monitor_reports_safe_reconnect_diagnostics_without_raw_errors():
    source = (ROOT / "core" / "residential_vision.py").read_text(
        encoding="utf-8", errors="replace")
    assert '"retry_count": entry["failures"]' in source
    assert '"last_error": entry["last_error"]' in source
    assert '"last_attempt_at": entry["last_attempt_at"]' in source
    assert '"last_success_at": entry.get("last_success_at", 0.0)' in source
    assert "Não foi possível abrir o fluxo RTSP." in source
    assert "Fluxo aberto, mas sem imagem válida." in source


def test_camera_list_displays_retry_count_and_safe_failure_reason():
    source = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    assert 'camera_status.get("retry_count", 0)' in source
    assert 'camera_status.get("last_error")' in source
    assert 'camera_status.get("retry_in", 0)' in source
    assert "retry {retry}s" in source
