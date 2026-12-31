"""Unit tests for local camera recording paths and OpenCV writer setup."""
from datetime import datetime

import pytest

from core import residential_recording as recording


class FakeWriter:
    def __init__(self, opened=True):
        self.opened = opened
        self.released = False

    def isOpened(self):
        return self.opened

    def release(self):
        self.released = True


class FakeCV2:
    def __init__(self, opened=True):
        self.writer = FakeWriter(opened)
        self.calls = []

    def VideoWriter_fourcc(self, *codec):
        self.calls.append(("fourcc", codec))
        return 1234

    def VideoWriter(self, path, fourcc, fps, size):
        self.calls.append(("writer", path, fourcc, fps, size))
        return self.writer


class Frame:
    shape = (720, 1280, 3)


def test_recording_path_is_timestamped_and_sanitizes_camera_id(tmp_path):
    stamp = datetime(2026, 12, 30, 14, 5, 6)
    path = recording.recording_path(tmp_path, "../../Gate:North", now=stamp)
    assert path.parent == tmp_path / "Recordings"
    assert path.name == "20261230_140506_______Gate_North.mp4"
    assert path.suffix == ".mp4"


def test_open_mp4_writer_uses_frame_size_and_fps(tmp_path):
    cv2 = FakeCV2()
    path = tmp_path / "camera.mp4"
    writer = recording.open_mp4_writer(cv2, path, Frame(), fps=25)
    assert writer is cv2.writer
    assert cv2.calls[-1] == ("writer", str(path), 1234, 25.0, (1280, 720))


def test_open_mp4_writer_falls_back_to_safe_fps(tmp_path):
    cv2 = FakeCV2()
    recording.open_mp4_writer(cv2, tmp_path / "camera.mp4", Frame(), fps=0)
    assert cv2.calls[-1][3] == 20.0


def test_open_mp4_writer_releases_failed_codec(tmp_path):
    cv2 = FakeCV2(opened=False)
    with pytest.raises(RuntimeError, match="codec MP4"):
        recording.open_mp4_writer(cv2, tmp_path / "camera.mp4", Frame())
    assert cv2.writer.released


def test_open_mp4_writer_rejects_invalid_frame(tmp_path):
    cv2 = FakeCV2()
    with pytest.raises(ValueError, match="Frame"):
        recording.open_mp4_writer(cv2, tmp_path / "camera.mp4", None)
    assert cv2.calls == []


def test_list_recordings_returns_newest_mp4_and_ignores_other_files(tmp_path):
    folder = tmp_path / "Recordings"
    folder.mkdir()
    older = folder / "older.mp4"
    newer = folder / "newer.mp4"
    ignored = folder / "notes.txt"
    older.write_bytes(b"old")
    newer.write_bytes(b"new")
    ignored.write_text("not a video", encoding="utf-8")
    import os
    os.utime(older, (100, 100))
    os.utime(newer, (200, 200))
    assert recording.list_recordings(tmp_path) == [newer, older]
    assert recording.list_recordings(tmp_path, limit=1) == [newer]


def test_list_recordings_empty_when_folder_missing(tmp_path):
    assert recording.list_recordings(tmp_path) == []
