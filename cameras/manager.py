"""Safe, optional RTSP camera streams.

Camera URLs and credentials stay in memory; this module never persists them.
OpenCV is imported lazily so the rest of JARVIS works without camera support.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from typing import Callable
from urllib.parse import urlsplit, urlunsplit


def redact_stream_uri(uri: str) -> str:
    """Return a log-safe RTSP URI with username/password removed."""
    try:
        parts = urlsplit(str(uri))
        if not parts.scheme:
            return "<invalid camera URI>"
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, "/<stream>", "", ""))
    except (TypeError, ValueError):
        return "<invalid camera URI>"


def _validate_uri(uri: str) -> str:
    if not isinstance(uri, str) or not uri.strip():
        raise ValueError("Informe o endereço RTSP da câmera.")
    value = uri.strip()
    parts = urlsplit(value)
    if parts.scheme.lower() not in {"rtsp", "rtsps"} or not parts.hostname:
        raise ValueError("O endereço deve usar RTSP ou RTSPS e informar o host.")
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("O endereço da câmera contém caracteres inválidos.")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError("A porta da câmera é inválida.") from exc
    return value


@dataclass(frozen=True)
class CameraConfig:
    """Runtime-only camera details; URI is excluded from repr to avoid leaks."""
    name: str
    uri: str = field(repr=False)
    open_timeout_ms: int = 5000
    read_timeout_ms: int = 5000

    def __post_init__(self):
        if not self.name or not self.name.strip():
            raise ValueError("Dê um nome para a câmera.")
        object.__setattr__(self, "uri", _validate_uri(self.uri))
        if not 250 <= int(self.open_timeout_ms) <= 60000:
            raise ValueError("O timeout de abertura deve ficar entre 250 e 60000 ms.")
        if not 250 <= int(self.read_timeout_ms) <= 60000:
            raise ValueError("O timeout de leitura deve ficar entre 250 e 60000 ms.")


class CameraStream:
    """One RTSP stream. Capture creation is injectable for deterministic tests."""

    def __init__(self, config: CameraConfig, capture_factory: Callable | None = None):
        self.config = config
        self._capture_factory = capture_factory
        self._capture = None
        self._lock = RLock()

    @property
    def connected(self) -> bool:
        with self._lock:
            return bool(self._capture is not None and self._capture.isOpened())

    def connect(self) -> bool:
        with self._lock:
            self.disconnect()
            if self._capture_factory is None:
                try:
                    import cv2
                except ImportError as exc:
                    raise RuntimeError(
                        "OpenCV não está instalado. Instale as dependências principais do JARVIS."
                    ) from exc
                factory = cv2.VideoCapture
                backend = getattr(cv2, "CAP_FFMPEG", 0)
                open_timeout = getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None)
                read_timeout = getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)
                params = []
                if open_timeout is not None:
                    params.extend([open_timeout, int(self.config.open_timeout_ms)])
                if read_timeout is not None:
                    params.extend([read_timeout, int(self.config.read_timeout_ms)])
                try:
                    try:
                        capture = factory(self.config.uri, backend, params) if params else factory(
                            self.config.uri, backend
                        )
                    except (TypeError, ValueError):
                        capture = factory(self.config.uri)
                except Exception:
                    raise self._connection_error() from None
            else:
                try:
                    capture = self._capture_factory(self.config.uri)
                except Exception:
                    raise self._connection_error() from None

            try:
                opened = capture is not None and capture.isOpened()
            except Exception:
                opened = False
            if not opened:
                if capture is not None:
                    try:
                        capture.release()
                    except Exception:
                        pass
                raise self._connection_error()

            self._capture = capture
            return True

    def _connection_error(self) -> ConnectionError:
        return ConnectionError(
            f"Não foi possível conectar à câmera '{self.config.name}' "
            f"({redact_stream_uri(self.config.uri)}). Verifique rede, URL e credenciais."
        )

    def read(self):
        """Return latest frame, or None when disconnected / unavailable."""
        with self._lock:
            if self._capture is None or not self._capture.isOpened():
                return None
            ok, frame = self._capture.read()
            return frame if ok else None

    def disconnect(self) -> None:
        with self._lock:
            capture, self._capture = self._capture, None
            if capture is not None:
                try:
                    capture.release()
                except Exception:
                    pass

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.disconnect()


class CameraManager:
    """Manage named RTSP streams without writing credentials to disk."""

    def __init__(self, capture_factory: Callable | None = None):
        self._capture_factory = capture_factory
        self._streams: dict[str, CameraStream] = {}
        self._lock = RLock()

    def add(self, name: str, uri: str) -> CameraStream:
        config = CameraConfig(name=name, uri=uri)
        with self._lock:
            if name in self._streams:
                raise ValueError(f"Já existe uma câmera chamada '{name}'.")
            stream = CameraStream(config, self._capture_factory)
            self._streams[name] = stream
            return stream

    def get(self, name: str) -> CameraStream | None:
        with self._lock:
            return self._streams.get(name)

    def names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._streams)

    def remove(self, name: str) -> bool:
        with self._lock:
            stream = self._streams.pop(name, None)
        if stream is None:
            return False
        stream.disconnect()
        return True

    def close_all(self) -> None:
        with self._lock:
            streams = tuple(self._streams.values())
            self._streams.clear()
        for stream in streams:
            stream.disconnect()
