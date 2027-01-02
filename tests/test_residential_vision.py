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


def test_camera_url_uses_rtsp_for_port_554_even_on_ip_kind():
    url = rv.camera_url({
        "kind": "ip", "host": "192.168.1.12", "port": 554,
        "path": "/stream", "username": "admin", "password": "pw",
    })
    assert url.startswith("rtsp://admin:pw@192.168.1.12:554/")
    assert rv.camera_url({
        "kind": "ip", "host": "192.168.1.12", "port": 80, "path": "/stream",
    }).startswith("http://192.168.1.12:80/")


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
    assert "def stop_live(" in overlay
    assert "JarvisResidentialLiveStream" in overlay
    assert "self._ptz_target_camera_id = str(camera_id)" in overlay
    assert "self._ptz_target_camera_id" in overlay.split(
        "def _get_ptz_controller", 1
    )[1].split("def _ptz_press", 1)[0]
    ptz_buttons = overlay.split("def _update_ptz_buttons", 1)[1].split(
        "def _get_ptz_controller", 1
    )[0]
    assert "self._ptz_target_camera_id" in ptz_buttons
    refresh_target = overlay.split("    def refresh(", 1)[1].split(
        "    def _start_preview_mode", 1
    )[0]
    assert "valid_camera_ids" in refresh_target
    assert "self._ptz_target_camera_id = None" in refresh_target
    camera_changed = overlay.split(
        "    def _on_live_camera_changed", 1
    )[1].split("    def _on_stream_finished", 1)[0]
    assert "if not camera_id:" in camera_changed
    assert "self._update_ptz_buttons()" in camera_changed
    assert "def release_fallback_slot(stream):" in overlay
    assert "dlg._fallback_released_streams" in overlay
    assert "weakref.WeakSet()" in overlay
    assert "slot_available = dlg._fallback_count < 2" in overlay
    assert "dlg._fallback_released_streams.add(stream)" in overlay
    assert "dlg._streams.remove(stream)" in overlay
    assert "release_fallback_slot(stream)" in overlay
    grid_ptz = overlay.split("def select_ptz_camera", 1)[1].split(
        "def assign_camera", 1
    )[0]
    assert grid_ptz.index("findData(camera_id)") < grid_ptz.index(
        "self._ptz_target_camera_id = str(camera_id)"
    )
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


def test_list_recordings_recognizes_ffmpeg_segment_names_and_camera_filter(tmp_path, monkeypatch):
    import os
    from core import residential_vision as rv

    root = tmp_path / "JarvisSecurity"
    folder = root / "recordings"
    folder.mkdir(parents=True)
    ffmpeg_segment = folder / "gatecam_20261230_141500.mp4"
    monitor_clip = root / "gatecam_1767104100_a1b2c3.mp4"
    other_camera = folder / "driveway_20261230_141500.mp4"
    for path in (ffmpeg_segment, monitor_clip, other_camera):
        path.write_bytes(b"video")
    os.utime(ffmpeg_segment, (300, 300))
    os.utime(monitor_clip, (200, 200))
    os.utime(other_camera, (100, 100))
    monkeypatch.setattr(rv, "SNAPSHOT_DIR", root)

    all_items = rv.list_recordings(limit=20)
    assert {item["camera_id"] for item in all_items} == {"gatecam", "driveway"}
    filtered = rv.list_recordings(camera_id="gatecam", limit=20)
    assert {item["path"] for item in filtered} == {
        str(ffmpeg_segment), str(monitor_clip)
    }
    assert rv.find_recording_for_event("gatecam", 300, window_s=5) == str(ffmpeg_segment)


def test_list_recordings_does_not_assign_camera_from_unrecognized_filename(tmp_path, monkeypatch):
    from core import residential_vision as rv

    root = tmp_path / "JarvisSecurity"
    root.mkdir()
    unknown = root / "manual-export.mp4"
    unknown.write_bytes(b"video")
    monkeypatch.setattr(rv, "SNAPSHOT_DIR", root)

    items = rv.list_recordings(limit=10)
    assert len(items) == 1
    assert items[0]["camera_id"] == ""
    assert rv.list_recordings(camera_id="gatecam", limit=10) == []


def test_cleanup_preserves_recent_ffmpeg_segment_even_when_over_disk_limit(tmp_path, monkeypatch):
    import time
    from core import residential_vision as rv

    root = tmp_path / "JarvisSecurity"
    recordings = root / "recordings"
    recordings.mkdir(parents=True)
    active = recordings / "gatecam_20261230_141500.mp4"
    # Sparse file: exceeds the 1 GiB minimum cleanup cap without allocating
    # the full amount of storage in the test environment.
    with active.open("wb") as stream:
        stream.truncate(1024 * 1024 * 1024 + 1)
    monkeypatch.setattr(rv, "SNAPSHOT_DIR", root)
    monkeypatch.setattr(rv, "_SEGMENT_SECONDS", 300.0)
    now = time.time()
    monkeypatch.setattr(rv.time, "time", lambda: now)
    active.touch()

    result = rv.cleanup_recordings(max_age_days=7, max_total_gb=1.0)
    assert result["deleted"] == 0
    assert active.exists()
