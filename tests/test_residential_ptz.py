"""Testes do controle PTZ DVRIP (sem rede real)."""
import json
import struct
import time

import pytest

from core import residential_ptz as ptz

_HEADER = ptz._HEADER


class FakeSocket:
    def __init__(self, replies):
        self._buffer = bytearray()
        for head, body in replies:
            self._buffer.extend(head + body)
        self.sent = []
        self.closed = False

    def settimeout(self, _value):
        pass

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, n):
        if not self._buffer:
            raise OSError("no reply")
        chunk = bytes(self._buffer[:n])
        del self._buffer[:n]
        return chunk

    def close(self):
        self.closed = True


def _reply(msg_id, payload, session=0x42, sequence=0):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\x0a\x00"
    head = struct.pack(_HEADER, 255, 0, session, sequence, msg_id, len(raw))
    return head, raw


def _parse_packet(packet):
    head = packet[:20]
    _, _v, session, sequence, msg_id, length = struct.unpack(_HEADER, head)
    body = packet[20:20 + length]
    return session, sequence, msg_id, json.loads(body[:-2].decode("utf-8"))


def _fake_camera():
    return {
        "id": "abc123",
        "host": "192.168.1.10",
        "username": "ejuu",
        "password": "SuperSecret99",
        "allowed_subnets": [],
        "port": 554,
        "path": "/cam/realmonitor?channel=1&subtype=0",
    }


def test_sofia_hash_is_deterministic_and_hides_password():
    digest = ptz.sofia_hash("SuperSecret99")
    assert len(digest) == 8
    assert digest == ptz.sofia_hash("SuperSecret99")
    assert digest != ptz.sofia_hash("another")
    assert "SuperSecret99" not in digest


def test_ptz_session_login_and_step(monkeypatch):
    login = {"Ret": 100, "SessionID": "0x00000042", "AliveInterval": 30}
    ok = {"Ret": 100}
    sock = FakeSocket([
        _reply(1000, login),   # login
        _reply(1400, ok),      # start DirectionLeft
        _reply(1400, ok),      # stop DirectionLeft
    ])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)

    with ptz.PTZSession(_fake_camera()) as session:
        session.step("left", duration=0.1)

    assert sock.closed
    assert len(sock.sent) == 3
    _, _, msg_id, login_payload = _parse_packet(sock.sent[0])
    assert msg_id == 1000
    assert login_payload["UserName"] == "ejuu"
    assert login_payload["PassWord"] == ptz.sofia_hash("SuperSecret99")
    assert "SuperSecret99" not in str(login_payload)

    _, _, msg_id, start = _parse_packet(sock.sent[1])
    assert msg_id == 1400
    assert start["Name"] == "OPPTZControl"
    assert start["OPPTZControl"]["Command"] == "DirectionLeft"
    assert start["OPPTZControl"]["Parameter"]["Preset"] == 65535

    _, _, msg_id, stop = _parse_packet(sock.sent[2])
    assert msg_id == 1400
    assert stop["OPPTZControl"]["Command"] == "DirectionLeft"
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == -1


def test_ptz_rejects_public_host_before_connecting(monkeypatch):
    called = []
    monkeypatch.setattr(
        ptz.socket, "create_connection", lambda *a, **kw: called.append(a)
    )
    cam = dict(_fake_camera(), host="8.8.8.8")
    result = ptz.ptz_step(cam, "right")
    assert result["ok"] is False
    assert "8.8.8.8" not in result["error"]
    assert not called


def test_ptz_rejects_unknown_direction(monkeypatch):
    sock = FakeSocket([_reply(1000, {"Ret": 100, "SessionID": "0x00000042"})])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)
    with ptz.PTZSession(_fake_camera()) as session:
        with pytest.raises(ptz.PTZError):
            session.command("spin")
    assert len(sock.sent) == 1


def test_ptz_login_failure_never_leaks_password(monkeypatch):
    sock = FakeSocket([_reply(1000, {"Ret": 106})])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)
    result = ptz.ptz_step(_fake_camera(), "up")
    assert result["ok"] is False
    assert "SuperSecret99" not in result["error"]
    assert "106" in result["error"]
    assert sock.closed


def test_ptz_stop_interrupts_step(monkeypatch):
    ok = {"Ret": 100}
    sock = FakeSocket([
        _reply(1000, {"Ret": 100, "SessionID": "0x00000042"}),
        _reply(1400, ok),
        _reply(1400, ok),
    ])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)
    session = ptz.PTZSession(_fake_camera()).open()
    session.command("right", start=True)
    session.stop()  # same socket/session, no extra start/stop pair
    assert len(sock.sent) == 3
    _, _, _, stop = _parse_packet(sock.sent[2])
    assert stop["OPPTZControl"]["Command"] == "DirectionRight"
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == -1
    session.close()


def test_ptz_direction_map_covers_pan_tilt_zoom():
    assert ptz.DIRECTIONS["left"] == "DirectionLeft"
    assert ptz.DIRECTIONS["right"] == "DirectionRight"
    assert ptz.DIRECTIONS["up"] == "DirectionUp"
    assert ptz.DIRECTIONS["down"] == "DirectionDown"
    assert ptz.DIRECTIONS["zoom_in"] == "ZoomTile"
    assert ptz.DIRECTIONS["zoom_out"] == "ZoomWide"


def test_ptz_defaults_are_gentle():
    assert ptz.DEFAULT_STEP <= 10
    assert ptz.DEFAULT_DURATION <= 0.3
    assert ptz.MIN_HOLD <= 0.2


def test_ptz_controller_press_release_short_tap(monkeypatch):
    ok = {"Ret": 100}
    sock = FakeSocket([
        _reply(1000, {"Ret": 100, "SessionID": "0x00000042"}),
        _reply(1400, ok),
        _reply(1400, ok),
    ])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)
    controller = ptz.PTZController(_fake_camera(), step=5)
    controller.press("up")
    assert controller.active
    controller.release(min_hold=0.02)
    deadline = time.monotonic() + 2.0
    while controller.active and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not controller.active
    assert len(sock.sent) == 3
    _, _, _, start = _parse_packet(sock.sent[1])
    _, _, _, stop = _parse_packet(sock.sent[2])
    assert start["OPPTZControl"]["Command"] == "DirectionUp"
    assert start["OPPTZControl"]["Parameter"]["Step"] == 5
    assert start["OPPTZControl"]["Parameter"]["Preset"] == 65535
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == -1
    controller.close()


def test_ptz_controller_force_stop(monkeypatch):
    ok = {"Ret": 100}
    sock = FakeSocket([
        _reply(1000, {"Ret": 100, "SessionID": "0x00000042"}),
        _reply(1400, ok),
        _reply(1400, ok),
    ])
    monkeypatch.setattr(ptz.socket, "create_connection", lambda *a, **kw: sock)
    controller = ptz.PTZController(_fake_camera(), step=8)
    controller.press("down")
    controller.stop()
    assert not controller.active
    assert len(sock.sent) == 3
    _, _, _, stop = _parse_packet(sock.sent[2])
    assert stop["OPPTZControl"]["Command"] == "DirectionDown"
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == -1
    controller.close()
