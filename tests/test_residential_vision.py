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


def test_split_dual_lens_frame_returns_fixed_and_ptz_halves():
    import numpy as np

    frame = np.zeros((120, 80, 3), dtype=np.uint8)
    frame[:60, :, :] = 10
    frame[60:, :, :] = 20
    fixed, ptz = rv.split_dual_lens_frame(frame)
    assert fixed.shape == (60, 80, 3)
    assert ptz.shape == (60, 80, 3)
    assert int(fixed[0, 0, 0]) == 10
    assert int(ptz[0, 0, 0]) == 20

    fixed_bottom, ptz_top = rv.split_dual_lens_frame(
        frame, fixed_position="bottom"
    )
    assert int(fixed_bottom[0, 0, 0]) == 20
    assert int(ptz_top[0, 0, 0]) == 10


def test_split_dual_lens_frame_leaves_normal_stream_untouched():
    import numpy as np

    landscape = np.zeros((80, 120, 3), dtype=np.uint8)
    square = np.zeros((100, 100, 3), dtype=np.uint8)
    assert rv.split_dual_lens_frame(landscape) is None
    assert rv.split_dual_lens_frame(square) is None
    assert rv.split_dual_lens_frame(None) is None


def test_encrypted_config_roundtrip_and_public_view():
    added = rv.add_camera(name="Portão", kind="ip", host="192.168.1.50",
                          username="admin", password="MinhaSenha@123",
                          split_dual_lens=True)
    cid = added["id"]
    assert "password" not in added

    raw = rv.CONFIG_PATH.read_text(encoding="utf-8")
    assert "MinhaSenha@123" not in raw
    assert "password_enc" in raw

    loaded = rv.load_cameras(include_secrets=True)
    assert loaded[0]["password"] == "MinhaSenha@123"
    assert loaded[0]["split_dual_lens"] is True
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
    from plugins import residential_vision as plugin
    assert plugin.PLUGIN["name"] == "residential_vision"
    actions = plugin.PLUGIN["parameters"]["properties"]["action"]["enum"]
    assert {"status", "list", "add", "test", "snapshot",
            "start_watch", "stop_watch"} <= set(actions)
    assert plugin.PLUGIN_SETTINGS
    from core import residential_vision as rv
    assert hasattr(rv, "ResidentialMonitor")

    window = (ROOT / "gui" / "window.py").read_text(encoding="utf-8")
    overlay = (ROOT / "gui" / "residential_vision_overlay.py").read_text(
        encoding="utf-8"
    )
    assert "ResidentialVisionOverlay" in window
    assert '"ResidentialVisionOverlay"' in window
    open_panel = window.split("def _open_residential_vision", 1)[1].split(
        "def _open_plugin_manager", 1
    )[0]
    assert 'getattr(self, "_residential_vision_overlay", None)' in open_panel
    assert "ov.refresh()" in open_panel
    assert 'QKeySequence("Ctrl+Shift+C")' in window
    assert 'HOME SECURITY' in window
    assert "self._open_residential_vision" in window
    ui = (ROOT / "ui.py").read_text(encoding="utf-8")
    assistant = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "def open_residential_vision(self)" in ui
    assert '"name": "open_residential_vision"' in assistant
    assert 'elif name == "open_residential_vision"' in assistant
    assert "Never use open_app for this" in assistant
    assert "rv.public_cameras()" in overlay
    assert "def _camera_dialog(self, camera=None)" in overlay
    assert "rv.add_camera(**fields)" in overlay
    assert 'rv.update_camera(camera["id"], **fields)' in overlay
    assert "rv.remove_camera(camera_id)" in overlay
    assert "def start_live(" in overlay
    assert "rv.load_cameras(include_secrets=True)" in overlay
    assert "rv._open_capture(" in overlay
    assert "self._stream_frame.emit(encoded.tobytes())" in overlay
    assert "rv.split_dual_lens_frame(frame)" in overlay
    assert 'if cam.get("split_dual_lens", False) else None' in overlay
    assert "split_lenses = QCheckBox(" in overlay
    assert '"split_dual_lens": split_lenses.isChecked()' in overlay
    assert "self._stream_dual_frame.emit(" in overlay
    assert "def _on_stream_dual_frame(" in overlay
    assert "LENTE FIXA" in overlay and "LENTE PTZ" in overlay
    assert "def stop_live(" in overlay
    assert "def toggle_recording(" in overlay
    assert "def show_recording_history(" in overlay
    assert "recording.list_recordings(rv.SNAPSHOT_DIR)" in overlay
    assert "QDesktopServices.openUrl(" in overlay
    assert "recording.open_mp4_writer(" in overlay
    assert "self._record_state.emit(\"SALVO:\" + str(saved_path))" in overlay
    assert "self._record_btn = self._action_button(\"● GRAVAR\", self.toggle_recording)" in overlay
    assert "JarvisResidentialLiveStream" in overlay
    assert "self._pending_camera_id = camera_id" in overlay
    assert "self._stream_finished.emit(camera_id)" in overlay
    assert "def _on_stream_finished(self, camera_id: str)" in overlay
    assert "self.start_live(pending)" in overlay
    assert "self._stream_failed = False" in overlay
    assert "self._stream_failed = True" in overlay
    assert "if not self._stream_failed:" in overlay
    assert "def _on_live_camera_changed(self, _index)" in overlay
    assert "self._live_camera.setCurrentIndex(selected_index)" in overlay
    assert "Alternando transmissão automaticamente." in overlay
    assert "Deixe vazio para manter a senha atual" in overlay
    assert "QMessageBox.StandardButton.No" in overlay
    refresh_section = overlay.split("    def refresh(", 1)[1].split(
        "\n    def ", 1
    )[0]
    assert "include_secrets=True" not in refresh_section
    assert '"password"' not in refresh_section.lower()


def test_camera_panel_keeps_network_work_off_the_ui_thread():
    overlay = (ROOT / "gui" / "residential_vision_overlay.py").read_text(
        encoding="utf-8"
    )
    assert 'threading.Thread(target=work' in overlay
    assert "_test_done = pyqtSignal(str, str)" in overlay
    assert "_discovery_done = pyqtSignal(str)" in overlay
