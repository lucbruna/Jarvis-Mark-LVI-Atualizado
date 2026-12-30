"""Controle PTZ (pan/tilt/zoom) para câmeras iCSee/XMEye via DVRIP TCP 34567.

As câmeras deste instalador não respondem a ONVIF, mas expõem o protocolo
proprietário DVRIP na porta 34567 (anunciado por /cgi-bin/login.cgi). Este
módulo implementa o subconjunto mínimo de login + OPPTZControl com timeout
limitado, validação de alvo e senhas nunca registradas em log.

Nenhuma credencial é retornada ao chamador: basta o ID da câmera cadastrada.
"""
from __future__ import annotations

import hashlib
import json
import socket
import struct
import threading
import time
from typing import Iterable

from core import residential_vision as rv

_DVRIP_PORT = 34567
_MSG_LOGIN = 1000
_MSG_PTZ = 1400
_HEADER = "BB2xII2xHI"  # 0xFF, version, 2 pad, session, sequence, 2 pad, msgid, len
_OK = (100, 150, 515)
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

# Comandos aceitos pelo OPPTZControl (firmware XMEye / Sofia).
DIRECTIONS = {
    "up": "DirectionUp",
    "down": "DirectionDown",
    "left": "DirectionLeft",
    "right": "DirectionRight",
    "left_up": "DirectionLeftUp",
    "left_down": "DirectionLeftDown",
    "right_up": "DirectionRightUp",
    "right_down": "DirectionRightDown",
    "zoom_in": "ZoomTile",
    "zoom_out": "ZoomWide",
}

_ZOOM_MIN_STEP = 12

DEFAULT_DURATION = 0.22   # toque curto: movimento pequeno e controlável
DEFAULT_STEP = 8          # velocidade baixa por padrão
MIN_HOLD = 0.12           # mínimo de giro para um toque rápido
MAX_DURATION = 3.0


def sofia_hash(password: str) -> str:
    """Hash MD5 exigido pelo login DVRIP-Web (EncryptType=MD5)."""
    digest = hashlib.md5(str(password or "").encode("utf-8")).digest()
    return "".join(_CHARS[sum(pair) % 62] for pair in zip(digest[::2], digest[1::2]))


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove credenciais antes de exibir mensagens ao usuário/log."""
    return rv.redact(str(text), secrets)


def _camera_target(cam: dict) -> str:
    host = str(cam.get("host") or "")
    return rv.validate_target(host, cam.get("allowed_subnets") or ())


def _get_camera(camera_or_id) -> dict:
    if isinstance(camera_or_id, dict):
        return camera_or_id
    camera_id = str(camera_or_id or "")
    for cam in rv.load_cameras(include_secrets=True):
        if cam.get("id") == camera_id:
            return cam
    raise ValueError("Câmera não encontrada para controle PTZ.")


class PTZError(RuntimeError):
    """Falha de rede/autenticação/comando ao acionar o PTZ."""


class PTZSession:
    """Sessão DVRIP de curta duração para uma única câmera.

    Usa RLock para que ``stop()`` possa ser chamado de outra thread enquanto
    ``step()`` aguarda a duração do giro, garantindo que o comando de parada
    trafegue na mesma sessão (e mesmo socket) do comando de movimento.
    """

    def __init__(self, camera_or_id, timeout: float = 2.5):
        self._cam = _get_camera(camera_or_id)
        self._host = _camera_target(self._cam)
        self._user = str(self._cam.get("username") or "")
        self._password = str(self._cam.get("password") or "")
        self._timeout = max(0.5, min(5.0, float(timeout)))
        self._lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._session = 0
        self._sequence = 0
        self._active_direction: str | None = None
        self._cancel = threading.Event()

    @property
    def host(self) -> str:
        return self._host

    def _recv_exact(self, length: int) -> bytes:
        sock = self._sock
        if sock is None:
            raise PTZError("Sessão PTZ encerrada.")
        buf = bytearray()
        deadline = time.monotonic() + self._timeout
        while len(buf) < length:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PTZError("Tempo esgotado aguardando a câmera PTZ.")
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(length - len(buf))
            except (OSError, socket.timeout) as exc:
                raise PTZError("A câmera não respondeu ao comando PTZ.") from exc
            if not chunk:
                raise PTZError("A câmera fechou a conexão PTZ.")
            buf.extend(chunk)
        return bytes(buf)

    def _send(self, msg_id: int, payload: dict) -> dict:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        body = raw + b"\x0a\x00"
        packet = struct.pack(
            _HEADER, 255, 0, self._session, self._sequence, msg_id, len(body)
        ) + body
        self._sequence += 1
        with self._lock:
            if self._sock is None:
                raise PTZError("Sessão PTZ encerrada.")
            try:
                self._sock.sendall(packet)
                head = self._recv_exact(20)
                _, _ver, self._session, _seq, _msgid, length = struct.unpack(_HEADER, head)
                reply = self._recv_exact(length)
            except PTZError:
                raise
            except (OSError, socket.timeout) as exc:
                raise PTZError("Falha de comunicação com a câmera PTZ.") from exc
        try:
            text = reply.decode("utf-8", "replace")
            start = text.find("{")
            end = text.rfind("}")
            if start < 0 or end <= start:
                return {}
            return json.loads(text[start:end + 1])
        except ValueError:
            return {}

    def open(self) -> "PTZSession":
        with self._lock:
            if self._sock is not None:
                return self
            try:
                sock = socket.create_connection((self._host, _DVRIP_PORT), self._timeout)
            except (OSError, socket.timeout) as exc:
                raise PTZError(
                    f"Não foi possível conectar ao controle PTZ de {self._host}:34567."
                ) from exc
            self._sock = sock
            self._session = 0
            self._sequence = 0
            try:
                reply = self._send(_MSG_LOGIN, {
                    "EncryptType": "MD5",
                    "LoginType": "DVRIP-Web",
                    "PassWord": sofia_hash(self._password),
                    "UserName": self._user,
                })
            except Exception:
                self.close()
                raise
            if reply.get("Ret") not in _OK:
                self.close()
                raise PTZError(
                    f"Login PTZ recusado por {self._host} (código {reply.get('Ret')})."
                )
        return self

    def close(self) -> None:
        with self._lock:
            sock = self._sock
            self._sock = None
            self._active_direction = None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def __enter__(self) -> "PTZSession":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def command(self, direction: str, start: bool = True,
                channel: int = 0, step: int = 30) -> bool:
        """Envia um comando OPPTZControl; ``start=False`` interrompe o giro."""
        key = str(direction or "").strip().lower()
        if key not in DIRECTIONS:
            raise PTZError(f"Comando PTZ desconhecido: {direction}")
        if self._sock is None:
            self.open()
        effective_step = max(1, min(100, int(step)))
        if key in ("zoom_in", "zoom_out"):
            effective_step = max(effective_step, _ZOOM_MIN_STEP)
        payload = {
            "AUX": {"Number": 0, "Status": "On"},
            "Channel": int(channel),
            "MenuOpts": "Enter",
            "POINT": {"bottom": 0, "left": 0, "right": 0, "top": 0},
            "Pattern": "Start",
            "Preset": 65535 if start else -1,
            "Step": effective_step,
            "Tour": 0,
        }
        reply = self._send(_MSG_PTZ, {
            "Name": "OPPTZControl",
            "SessionID": "0x%08X" % self._session,
            "OPPTZControl": {"Command": DIRECTIONS[key], "Parameter": payload},
        })
        ret = reply.get("Ret")
        if ret not in _OK:
            raise PTZError(f"Câmera recusou o comando PTZ (código {ret}).")
        with self._lock:
            self._active_direction = key if start else None
        return True

    def stop(self) -> None:
        """Interrompe o movimento em andamento, se houver."""
        self._cancel.set()
        with self._lock:
            direction = self._active_direction
        if direction and self._sock is not None:
            try:
                self.command(direction, start=False)
            except PTZError:
                pass

    def step(self, direction: str, duration: float = DEFAULT_DURATION,
             channel: int = 0, step: int = DEFAULT_STEP) -> None:
        """Gira por ``duration`` segundos e envia parada na mesma sessão."""
        seconds = max(0.1, min(MAX_DURATION, float(duration)))
        self._cancel.clear()
        self.command(direction, start=True, channel=channel, step=step)
        try:
            deadline = time.monotonic() + seconds
            while not self._cancel.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cancel.wait(min(remaining, 0.05))
        finally:
            if self._sock is not None and self._active_direction:
                self.command(self._active_direction, start=False, channel=channel, step=step)
            self._cancel.clear()


def ptz_step(camera_or_id, direction: str, duration: float = DEFAULT_DURATION,
             channel: int = 0, step: int = DEFAULT_STEP) -> dict:
    """API convenience: executa um passo PTZ e devolve ``{"ok": ...}``."""
    try:
        with PTZSession(camera_or_id) as session:
            session.step(direction, duration=duration, channel=channel, step=step)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": redact(str(exc))}


class PTZController:
    """Controle de pressionar-e-soltar: toque curto dá um passo suave;
    manter pressionado gira continuamente até soltar ou acionar ``stop()``.

    O comando de parada sempre trafega na mesma sessão do movimento, e uma
    geração incremental descarta paradas obsoletas quando o usuário pressiona
    outro botão rapidamente.
    """

    def __init__(self, camera_or_id, step: int = DEFAULT_STEP,
                 channel: int = 0, on_error=None):
        self._camera = camera_or_id
        self._step = max(1, min(100, int(step)))
        self._channel = int(channel)
        self._on_error = on_error
        self._lock = threading.RLock()
        self._session: PTZSession | None = None
        self._active: str | None = None
        self._generation = 0
        self._press_at = 0.0
        self._cancel = threading.Event()
        self._finish_thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active is not None

    def _report_error(self, exc: Exception) -> None:
        if self._on_error is not None:
            try:
                self._on_error(redact(str(exc)))
            except Exception:
                pass

    def _close_session(self, session: PTZSession) -> None:
        with self._lock:
            if self._session is session:
                self._session = None
                self._active = None
        session.close()

    def press(self, direction: str) -> None:
        with self._lock:
            self._cancel.set()
            self._generation += 1
            generation = self._generation
            if self._active and self._session is not None:
                try:
                    self._session.command(self._active, start=False,
                                          channel=self._channel, step=self._step)
                except PTZError:
                    self._close_session(self._session)
            if self._session is None:
                session = PTZSession(self._camera)
                session.open()
                self._session = session
            session = self._session
            try:
                session.command(direction, start=True,
                                channel=self._channel, step=self._step)
            except Exception:
                self._close_session(session)
                raise
            self._active = direction
            self._press_at = time.monotonic()
            self._cancel.clear()
            return generation

    def release(self, min_hold: float = MIN_HOLD) -> None:
        with self._lock:
            session = self._session
            direction = self._active
            generation = self._generation
            elapsed = time.monotonic() - self._press_at
        if session is None or direction is None:
            return
        hold = float(min_hold)
        if direction in ("zoom_in", "zoom_out"):
            hold = max(hold, 0.35)
        delay = max(0.0, hold - elapsed)
        self._cancel.clear()

        def finish():
            if delay > 0:
                self._cancel.wait(delay)
            with self._lock:
                stale = generation != self._generation
            if stale:
                return
            try:
                session.command(direction, start=False,
                                channel=self._channel, step=self._step)
            except Exception as exc:
                self._report_error(exc)
            finally:
                self._close_session(session)

        with self._lock:
            self._finish_thread = threading.Thread(
                target=finish, daemon=True, name="JarvisPTZRelease"
            )
            self._finish_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._cancel.set()
            self._generation += 1
            session = self._session
            direction = self._active
        if session is None or direction is None:
            return
        try:
            session.command(direction, start=False,
                            channel=self._channel, step=self._step)
        except Exception as exc:
            self._report_error(exc)
        finally:
            self._close_session(session)

    def close(self) -> None:
        with self._lock:
            self._cancel.set()
            self._generation += 1
            session = self._session
            self._session = None
            self._active = None
        if session is not None:
            session.close()
