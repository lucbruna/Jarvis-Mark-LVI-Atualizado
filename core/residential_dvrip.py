"""Local DVRIP/PTZ transport for compatible iCSee/XMEye (Xiongmai) cameras.

Protocol reference: gboulvin/Gladys-ICSeePTZ (Apache-2.0), whose documented
DVRIP framing and OPPTZControl commands informed this isolated implementation.
This module is deliberately opt-in: it sends commands only to a validated LAN
address, bounds every movement to five seconds, and always attempts STOP.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import time
from typing import Callable

from core import residential_vision as rv

DEFAULT_PORT = 34567
HEADER_SIZE = 20
MAX_PAYLOAD = 8 * 1024 * 1024
MAX_MOVE_SECONDS = 5.0
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

PTZ_COMMANDS = {
    "up": "DirectionUp",
    "down": "DirectionDown",
    "left": "DirectionLeft",
    "right": "DirectionRight",
    "zoom_in": "ZoomTile",
    "zoom_out": "ZoomWide",
}
PTZ_START = 65535
PTZ_STOP = -1


class DVRIPError(RuntimeError):
    """Safe, credential-free DVRIP error."""


def sofia_hash(password: str = "") -> str:
    """Return the eight-character Sofia/MD5 password digest used by DVRIP."""
    digest = hashlib.md5(password.encode("utf-8")).digest()
    return "".join(
        ALPHABET[(digest[i] + digest[i + 1]) % len(ALPHABET)]
        for i in range(0, len(digest), 2)
    )


def encode_packet(message_id: int, payload, session: int = 0,
                  sequence: int = 1) -> bytes:
    if isinstance(payload, bytes):
        body = payload
    elif payload:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n\0"
    else:
        body = b""
    if len(body) > MAX_PAYLOAD:
        raise DVRIPError("Pacote DVRIP excede o limite permitido.")
    header = bytearray(HEADER_SIZE)
    header[0] = 0xFF
    header[1] = 0x01
    header[4:8] = int(session).to_bytes(4, "little", signed=False)
    header[8:12] = int(sequence).to_bytes(4, "little", signed=False)
    header[14:16] = int(message_id).to_bytes(2, "little", signed=False)
    header[16:20] = len(body).to_bytes(4, "little", signed=False)
    return bytes(header) + body


def decode_packet(header: bytes, payload: bytes) -> dict:
    if len(header) != HEADER_SIZE or header[0] != 0xFF or header[1] != 0x01:
        raise DVRIPError("Resposta DVRIP inválida.")
    length = int.from_bytes(header[16:20], "little")
    if length != len(payload) or length > MAX_PAYLOAD:
        raise DVRIPError("Tamanho da resposta DVRIP inválido.")
    return {
        "session": int.from_bytes(header[4:8], "little"),
        "sequence": int.from_bytes(header[8:12], "little"),
        "message_id": int.from_bytes(header[14:16], "little"),
        "payload": payload,
    }


class DVRIPPTZClient:
    """One short-lived authenticated LAN session for one bounded PTZ action."""

    def __init__(self, host: str, username: str = "admin", password: str = "",
                 port: int = DEFAULT_PORT, timeout: float = 3.0,
                 allowed_subnets=(), socket_factory: Callable = socket.socket):
        self.host = host
        self.username = str(username or "admin")
        self.password = str(password or "")
        self.port = int(port)
        self.timeout = max(0.5, min(10.0, float(timeout)))
        self.allowed_subnets = allowed_subnets
        self.socket_factory = socket_factory
        self.sock = None
        self.session = 0
        self.sequence = 0
        self._pinned_ip = None

    def _recv_exact(self, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            part = self.sock.recv(size - len(chunks))
            if not part:
                raise DVRIPError("A câmera encerrou a sessão DVRIP.")
            chunks.extend(part)
        return bytes(chunks)

    def _request(self, message_id: int, payload) -> dict:
        self.sequence += 1
        self.sock.sendall(encode_packet(
            message_id, payload, session=self.session, sequence=self.sequence
        ))
        header = self._recv_exact(HEADER_SIZE)
        length = int.from_bytes(header[16:20], "little")
        if length > MAX_PAYLOAD:
            raise DVRIPError("Resposta DVRIP excedeu o limite permitido.")
        packet = decode_packet(header, self._recv_exact(length))
        if packet["message_id"] != message_id + 1:
            raise DVRIPError("A câmera respondeu com um comando DVRIP inesperado.")
        try:
            body = json.loads(packet["payload"].rstrip(b"\0\r\n").decode("utf-8")) if packet["payload"] else {}
        except (ValueError, UnicodeDecodeError):
            raise DVRIPError("Não foi possível interpretar a resposta DVRIP.") from None
        ret = body.get("Ret")
        if ret is not None and ret not in (100, 515):
            # Never include the raw payload: some firmware echoes account data.
            messages = {103: "comando não permitido", 105: "sessão não autenticada",
                        106: "usuário ou senha incorretos", 107: "sem permissão",
                        108: "tempo esgotado", 117: "comando não suportado",
                        203: "senha incorreta", 206: "usuário bloqueado"}
            raise DVRIPError("DVRIP: " + messages.get(ret, f"código {ret}"))
        return body

    def connect(self) -> dict:
        try:
            self._pinned_ip = rv.validate_target(self.host, self.allowed_subnets)
            ipaddress.ip_address(self._pinned_ip)
            self.sock = self.socket_factory(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect((self._pinned_ip, self.port))
            answer = self._request(1000, {
                "EncryptType": "MD5",
                "LoginType": "DVRIP-Web",
                "PassWord": sofia_hash(self.password),
                "UserName": self.username,
            })
            session_text = str(answer.get("SessionID", ""))
            try:
                self.session = int(session_text, 16)
            except ValueError:
                self.session = 0
            if not self.session:
                raise DVRIPError("A câmera não forneceu uma sessão DVRIP válida.")
            return answer
        except DVRIPError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            # Do not leak URL/user/password or raw firmware response.
            raise DVRIPError("Não foi possível autenticar na câmera pelo DVRIP.") from None

    def _ptz(self, command: str, preset: int, speed: int, channel: int = 0):
        return self._request(1400, {
            "Name": "OPPTZControl",
            "SessionID": f"0x{self.session:08X}",
            "OPPTZControl": {
                "Command": command,
                "Parameter": {
                    "AUX": {"Number": 0, "Status": "On"},
                    "Channel": int(channel),
                    "MenuOpts": "Enter",
                    "POINT": {"bottom": 0, "left": 0, "right": 0, "top": 0},
                    "Pattern": "SetBegin",
                    "Preset": int(preset),
                    "Step": int(speed),
                    "Tour": 0,
                },
            },
        })

    def move_for(self, direction: str, seconds: float = 1.0,
                 speed: int = 5, channel: int = 0) -> None:
        command = PTZ_COMMANDS.get(str(direction).lower())
        if not command:
            raise DVRIPError("Direção PTZ não reconhecida.")
        duration = max(0.1, min(MAX_MOVE_SECONDS, float(seconds)))
        motor_speed = max(1, min(8, int(speed)))
        self.connect()
        started = False
        try:
            self._ptz(command, PTZ_START, motor_speed, channel)
            started = True
            time.sleep(duration)
        finally:
            if started and self.sock is not None:
                try:
                    self._ptz(command, PTZ_STOP, motor_speed, channel)
                except Exception:
                    # Closing the DVRIP session is the final motor-stop fallback.
                    pass
            self.close()

    def close(self) -> None:
        sock, self.sock = self.sock, None
        self.session = 0
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
