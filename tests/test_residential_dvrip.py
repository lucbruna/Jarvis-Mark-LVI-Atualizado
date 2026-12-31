"""Protocol-level tests for the local DVRIP PTZ driver; no camera/network used."""
import json
import socket

import pytest

from core import residential_dvrip as dvrip
from core import residential_vision as rv


def response(message_id, body, session=1):
    payload = json.dumps(body, separators=(",", ":")).encode() + b"\n\0"
    header = bytearray(dvrip.HEADER_SIZE)
    header[0] = 0xFF
    header[1] = 0x01
    header[4:8] = session.to_bytes(4, "little")
    header[14:16] = message_id.to_bytes(2, "little")
    header[16:20] = len(payload).to_bytes(4, "little")
    return bytes(header) + payload


class FakeSocket:
    def __init__(self, replies):
        self.replies = bytearray(replies)
        self.sent = []
        self.closed = False

    def settimeout(self, _timeout):
        pass

    def connect(self, address):
        self.address = address

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        chunk = bytes(self.replies[:size])
        del self.replies[:size]
        return chunk

    def shutdown(self, _how):
        pass

    def close(self):
        self.closed = True


def unpack_request(packet):
    length = int.from_bytes(packet[16:20], "little")
    body = json.loads(packet[20:20 + length].rstrip(b"\0\r\n"))
    return int.from_bytes(packet[14:16], "little"), body


def test_sofia_hash_is_stable_and_eight_characters():
    assert dvrip.sofia_hash("admin123") == dvrip.sofia_hash("admin123")
    assert len(dvrip.sofia_hash("admin123")) == 8
    assert dvrip.sofia_hash("different") != dvrip.sofia_hash("admin123")


def test_packet_has_dvrip_header_and_json_terminator():
    packet = dvrip.encode_packet(1400, {"Name": "OPPTZControl"}, session=7, sequence=9)
    assert len(packet) > dvrip.HEADER_SIZE
    assert packet[0] == 0xFF
    assert packet[1] == 0x01
    assert int.from_bytes(packet[4:8], "little") == 7
    assert int.from_bytes(packet[8:12], "little") == 9
    assert int.from_bytes(packet[14:16], "little") == 1400
    assert packet.endswith(b"\n\0")


def test_move_for_sends_start_and_stop_and_caps_duration(monkeypatch):
    replies = b"".join([
        response(1001, {"Ret": 100, "SessionID": "0x00000001", "ChannelNum": 2}),
        response(1401, {"Ret": 100}),
        response(1401, {"Ret": 100}),
    ])
    fake = FakeSocket(replies)
    monkeypatch.setattr(rv, "validate_target", lambda *_args: "192.168.1.7")
    sleeps = []
    monkeypatch.setattr(dvrip.time, "sleep", lambda seconds: sleeps.append(seconds))
    client = dvrip.DVRIPPTZClient(
        "192.168.1.7", username="admin", password="safe",
        socket_factory=lambda *_args: fake,
    )

    client.move_for("left", seconds=99, speed=20, channel=1)

    assert sleeps == [5.0]
    assert fake.closed is True
    assert len(fake.sent) == 3
    login_id, login = unpack_request(fake.sent[0])
    assert login_id == 1000
    assert login["UserName"] == "admin"
    assert login["PassWord"] == dvrip.sofia_hash("safe")
    start_id, start = unpack_request(fake.sent[1])
    stop_id, stop = unpack_request(fake.sent[2])
    assert start_id == stop_id == 1400
    assert start["OPPTZControl"]["Parameter"]["Preset"] == dvrip.PTZ_START
    assert stop["OPPTZControl"]["Parameter"]["Preset"] == dvrip.PTZ_STOP
    assert start["OPPTZControl"]["Parameter"]["Channel"] == 1
    assert start["OPPTZControl"]["Parameter"]["Step"] == 8


def test_public_target_is_rejected_before_socket_creation(monkeypatch):
    def reject(*_args):
        raise rv.SecurityError("public target blocked")

    created = []
    monkeypatch.setattr(rv, "validate_target", reject)
    client = dvrip.DVRIPPTZClient(
        "8.8.8.8", socket_factory=lambda *_args: created.append(True)
    )
    with pytest.raises(dvrip.DVRIPError):
        client.connect()
    assert created == []


def test_unknown_direction_is_rejected_without_connecting():
    client = dvrip.DVRIPPTZClient("192.168.1.7")
    with pytest.raises(dvrip.DVRIPError, match="Direção"):
        client.move_for("spin")


def test_decode_rejects_wrong_dvrip_version():
    header = bytearray(dvrip.HEADER_SIZE)
    header[0] = 0xFF
    header[1] = 0x00
    with pytest.raises(dvrip.DVRIPError, match="inválida"):
        dvrip.decode_packet(bytes(header), b"")


def test_request_rejects_same_message_id_as_response():
    fake = FakeSocket(response(1400, {"Ret": 100}))
    client = dvrip.DVRIPPTZClient("192.168.1.7", socket_factory=lambda *_args: fake)
    client.sock = fake
    with pytest.raises(dvrip.DVRIPError, match="inesperado"):
        client._request(1400, {"Name": "OPPTZControl"})
