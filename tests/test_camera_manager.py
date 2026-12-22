from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from cameras.manager import CameraConfig, CameraManager, CameraStream, redact_stream_uri


class FakeCapture:
    def __init__(self, uri):
        self.uri = uri
        self.open = True
        self.released = False
    def isOpened(self):
        return self.open
    def read(self):
        return True, b"frame"
    def release(self):
        self.released = True
        self.open = False


def test_accepts_rtsp_and_rtsps():
    assert CameraConfig("Entrada", "rtsp://192.168.1.20:554/live").name == "Entrada"
    assert CameraConfig("Garagem", "rtsps://camera.local/live").name == "Garagem"


@pytest.mark.parametrize("uri", ["", "http://192.168.1.20/live", "rtsp:///missing-host"])
def test_rejects_invalid_stream_uri(uri):
    with pytest.raises(ValueError):
        CameraConfig("Entrada", uri)


def test_uri_is_not_exposed_by_repr_and_redaction_removes_credentials():
    uri = "rtsp://admin:super-secret@192.168.1.20:554/live"
    cfg = CameraConfig("Entrada", uri)
    assert "super-secret" not in repr(cfg)
    safe = redact_stream_uri(uri)
    assert "admin" not in safe and "super-secret" not in safe
    assert "192.168.1.20" in safe


def test_stream_connect_read_and_disconnect():
    created = []
    def factory(uri):
        cap = FakeCapture(uri)
        created.append(cap)
        return cap
    stream = CameraStream(CameraConfig("Entrada", "rtsp://192.168.1.20/live"), factory)
    assert stream.connect() is True
    assert stream.connected
    assert stream.read() == b"frame"
    stream.disconnect()
    assert created[0].released
    assert not stream.connected


def test_manager_prevents_duplicate_names_and_closes_streams():
    captures = []
    def factory(uri):
        cap = FakeCapture(uri)
        captures.append(cap)
        return cap
    manager = CameraManager(factory)
    manager.add("Entrada", "rtsp://192.168.1.20/live").connect()
    with pytest.raises(ValueError):
        manager.add("Entrada", "rtsp://192.168.1.21/live")
    assert manager.names() == ("Entrada",)
    manager.close_all()
    assert captures[0].released
    assert manager.names() == ()


def test_failed_connection_releases_capture_and_uses_safe_error():
    class Closed(FakeCapture):
        def __init__(self, uri):
            super().__init__(uri)
            self.open = False
    made = []
    def factory(uri):
        cap = Closed(uri)
        made.append(cap)
        return cap
    stream = CameraStream(CameraConfig("Entrada", "rtsp://admin:secret@192.168.1.20/live"), factory)
    with pytest.raises(ConnectionError) as err:
        stream.connect()
    assert "secret" not in str(err.value) and "admin" not in str(err.value)
    assert made[0].released


def test_factory_exception_does_not_leak_camera_credentials():
    def broken_factory(uri):
        raise RuntimeError(f"decoder failed for {uri}")
    stream = CameraStream(
        CameraConfig("Entrada", "rtsp://admin:secret@192.168.1.20/live?token=private"),
        broken_factory,
    )
    with pytest.raises(ConnectionError) as err:
        stream.connect()
    message = str(err.value)
    assert "secret" not in message
    assert "admin" not in message
    assert "private" not in message
    assert "192.168.1.20" in message
