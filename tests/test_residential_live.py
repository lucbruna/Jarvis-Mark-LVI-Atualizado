"""Regression tests for the PyAV-based RTSP audio+video live reader."""
import sys
import threading
import types

import pytest

from core import residential_live as live
from core import residential_vision as rv


def test_livestream_rejects_public_ip_before_opening():
    stream = live.LiveStream("rtsp://admin:SuperSecret99@8.8.8.8/stream", lambda _b: None)
    stream.start()
    stream.stop()
    assert "SuperSecret" not in stream.last_error
    assert stream.status.startswith("ERRO:")
    assert isinstance(rv.SecurityError("x"), Exception)


def test_livestream_stop_before_start_is_safe():
    stream = live.LiveStream("rtsp://admin:pw@192.168.1.7:554/stream", lambda _b: None)
    stream.stop()
    assert stream.status == ""


def test_livestream_survives_missing_av(monkeypatch):
    monkeypatch.setitem(sys.modules, "av", None)
    stream = live.LiveStream("rtsp://admin:pw@192.168.1.7:554/stream", lambda _b: None)
    stream.start()
    stream.stop()
    assert stream.status.startswith("ERRO:")
    assert "pw" not in stream.last_error


def test_livestream_emits_video_and_audio(monkeypatch):
    pytest.importorskip("av")
    import av
    import numpy as np

    video_done = threading.Event()
    audio_done = threading.Event()

    class FakeVideoFrame:
        def to_ndarray(self, format="bgr24"):
            return np.zeros((16, 16, 3), dtype=np.uint8)

    class FakeAudioFrame:
        def to_ndarray(self):
            return np.zeros(320, dtype=np.int16)

    class FakeAudioStream:
        pass

    class FakePacket:
        def decode(self):
            yield FakeVideoFrame()
            yield FakeAudioFrame()

    class FakeContainer:
        def __init__(self):
            self.streams = type("S", (), {"audio": [FakeAudioStream()]})()
            self.closed = False

        def demux(self, video=0, audio=0):
            yield FakePacket()

        def close(self):
            self.closed = True

    class FakeResampler:
        def __init__(self, **_kwargs):
            pass

        def resample(self, frame):
            return frame

    writes = []

    class FakeAudioOut:
        def start(self):
            pass

        def write(self, pcm):
            writes.append(pcm)
            audio_done.set()

        def close(self):
            pass

    fake_container = FakeContainer()
    monkeypatch.setattr(av, "open", lambda *a, **k: fake_container, raising=False)
    monkeypatch.setattr(av, "VideoFrame", FakeVideoFrame, raising=False)
    monkeypatch.setattr(av, "AudioFrame", FakeAudioFrame, raising=False)
    monkeypatch.setattr(av.audio, "AudioResampler", FakeResampler, raising=False)
    monkeypatch.setattr(av, "AudioResampler", FakeResampler, raising=False)

    # Test the audio pipeline without requiring native PortAudio or a device.
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawOutputStream = lambda **_kwargs: FakeAudioOut()
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    frames = []

    def on_video(data):
        frames.append(data)
        video_done.set()

    stream = live.LiveStream(
        "rtsp://ysaa:wk5uyx@192.168.1.7:554/cam/realmonitor?channel=1&subtype=0",
        on_video,
    )
    stream.start()
    assert video_done.wait(3.0), "worker did not emit a video frame"
    assert audio_done.wait(3.0), "worker did not write audio PCM"
    stream.stop()

    assert len(frames) == 1
    assert frames[0].startswith(b"\\xff\\xd8")
    assert stream.audio_enabled is True
    assert len(writes) == 1
    assert fake_container.closed is True
