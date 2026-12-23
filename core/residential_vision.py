"""
core/residential_vision.py - Visão e Segurança Residencial para câmeras Wi-Fi/IP.

Independente do HUD e do webcam local: cadastra câmeras da rede local por IP,
RTSP ou descoberta ONVIF, testa conexão, captura snapshots e detecta eventos
(movimento e pessoas) com processamento leve em CPU (OpenCV HOG + MOG2), sem
depender de GPU ou de modelos locais pesados.

Segurança por desenho (opt-in):
  * Nenhuma câmera é conectada sem cadastro explícito; o monitor fica DESLIGADO
    por padrão.
  * Apenas endereços da rede local (privados/loopback/link-local, ou subnets
    permitidas explicitamente) são aceitos — bloqueia SSRF para a internet e
    para metadados de nuvem.
  * Senhas são cifradas em repouso (Fernet ou DPAPI no Windows) e nunca entram
    em logs, mensagens de erro ou na lista devolvida à interface.
  * Arquivos de configuração e snapshots são ignorados pelo git.

Uso típico:
    from core import residential_vision as rv
    rv.add_camera(name="Portão", kind="ip", host="192.168.1.50",
                  username="admin", password="...")
    rv.test_camera(rv.load_cameras()[0])
    monitor = rv.ResidentialMonitor(on_event=my_callback)
    monitor.start()
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import socket
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "residential_cameras.json"
KEY_PATH = CONFIG_DIR / ".residential_key"
EVENTS_PATH = CONFIG_DIR / "residential_events.json"
SNAPSHOT_DIR = BASE_DIR / "JarvisSecurity"

KINDS = ("ip", "rtsp", "onvif")
EVENT_KINDS = ("motion", "person", "connection_lost", "connection_restored")
MAX_EVENTS = 200
_DEFAULT_COOLDOWN = 30.0
_ONVIF_MULTICAST = "239.255.255.250"
_ONVIF_PORT = 3702

# Sub-redes reservadas que nunca devem ser alvo de câmera, mesmo quando o
# usuário libera uma CIDR customizada (endereço de metadados de cloud / link
# local de provedor).
_BLOCKED_NETS = (
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("100.100.100.200/32"),
)


class SecurityError(ValueError):
    """Alvo ou credencial rejeitada pela política de segurança local."""


# ── Secrets: cifra em repouso e redação em texto ─────────────────────────────

def _restrict_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt":
        # Remove acesso de outros usuários no NTFS quando possível.
        try:
            import subprocess
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r",
                 f"{os.environ.get('USERNAME', '')}:F"],
                capture_output=True, timeout=3, check=False,
            )
        except Exception:
            pass


def _machine_key() -> bytes:
    if not KEY_PATH.exists():
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        key = os.urandom(32)
        tmp = KEY_PATH.with_suffix(".tmp")
        tmp.write_bytes(key)
        _restrict_permissions(tmp)
        os.replace(tmp, KEY_PATH)
    return KEY_PATH.read_bytes()


def _encrypt(secret: str) -> str:
    """Cifra uma senha. Fernet (cryptography) ou DPAPI no Windows."""
    if not secret:
        return ""
    try:
        from cryptography.fernet import Fernet
        return "fernet:" + Fernet(base64.urlsafe_b64encode(_machine_key()))\
            .encrypt(secret.encode("utf-8")).decode("ascii")
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            class _DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD),
                            ("pbData", ctypes.POINTER(ctypes.c_byte))]
            crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            crypt32.CryptProtectData.argtypes = [
                ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR,
                ctypes.POINTER(_DATA_BLOB), wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD,
                ctypes.POINTER(_DATA_BLOB)]
            crypt32.CryptProtectData.restype = wintypes.BOOL
            raw = secret.encode("utf-8")
            src = _DATA_BLOB(len(raw), ctypes.cast(
                ctypes.create_string_buffer(raw), ctypes.POINTER(ctypes.c_byte)))
            dst = _DATA_BLOB()
            if not crypt32.CryptProtectData(ctypes.byref(src), None, None, None,
                                            None, 0, ctypes.byref(dst)):
                raise OSError("CryptProtectData failed")
            blob = ctypes.string_at(dst.pbData, dst.cbData)
            crypt32.CryptFreeBlob.argtypes = [ctypes.POINTER(_DATA_BLOB)]
            crypt32.CryptFreeBlob(ctypes.byref(dst))
            return "dpapi:" + base64.b64encode(blob).decode("ascii")
        except Exception:
            pass
    raise SecurityError(
        "Não é possível cifrar a senha da câmera: instale cryptography "
        "(pip install cryptography) ou execute no Windows com DPAPI."
    )


def _decrypt(stored: str) -> str:
    if not stored:
        return ""
    try:
        if stored.startswith("fernet:"):
            from cryptography.fernet import Fernet
            return Fernet(base64.urlsafe_b64encode(_machine_key()))\
                .decrypt(stored[7:].encode("ascii")).decode("utf-8")
        if stored.startswith("dpapi:") and os.name == "nt":
            import ctypes
            from ctypes import wintypes
            class _DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD),
                            ("pbData", ctypes.POINTER(ctypes.c_byte))]
            crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            crypt32.CryptUnprotectData.argtypes = [
                ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
                ctypes.POINTER(_DATA_BLOB), wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD,
                ctypes.POINTER(_DATA_BLOB)]
            crypt32.CryptUnprotectData.restype = wintypes.BOOL
            raw = base64.b64decode(stored[6:])
            src = _DATA_BLOB(len(raw), ctypes.cast(
                ctypes.create_string_buffer(raw), ctypes.POINTER(ctypes.c_byte)))
            dst = _DATA_BLOB()
            if not crypt32.CryptUnprotectData(ctypes.byref(src), None, None,
                                              None, None, 0, ctypes.byref(dst)):
                raise OSError("CryptUnprotectData failed")
            out = ctypes.string_at(dst.pbData, dst.cbData).decode("utf-8")
            crypt32.CryptFreeBlob.argtypes = [ctypes.POINTER(_DATA_BLOB)]
            crypt32.CryptFreeBlob(ctypes.byref(dst))
            return out
    except Exception:
        return ""
    # Formato legado (não cifrado) — aceito somente na leitura para migrate.
    return stored


_URI_RE = re.compile(
    r"(?P<scheme>rtsp|rtsps|http|https)://(?P<auth>[^\s/@]+@)?"
    r"(?P<host>[^\s/?#]+)(?:/[^\s?#]*)?(?:\?[^\s#]*)?",
    re.IGNORECASE,
)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove senhas, caminho e tokens de URL antes de logar/mostrar.

    Endereços de stream frequentemente carregam segredos no caminho ou na query
    (ex.: ``?token=...``), não só em ``user:pass@host``. Por isso o caminho e a
    query são substituídos por ``/<stream>`` e o host é preservado para diagnose.
    """
    out = str(text or "")
    for secret in list(secrets) + _known_secrets():
        if secret and len(secret) >= 2:
            out = out.replace(secret, "***")

    def _clean_uri(match: re.Match) -> str:
        auth = match.group("auth") or ""
        if auth:
            user = auth[:-1].split(":", 1)[0]
            auth = (user + ":***@") if ":" in auth[:-1] else "***@"
        return f"{match.group('scheme')}://{auth}{match.group('host')}/<stream>"

    return _URI_RE.sub(_clean_uri, out)


def _known_secrets() -> list[str]:
    try:
        return [c.get("password", "") for c in load_cameras(include_secrets=True)
                if c.get("password")]
    except Exception:
        return []


# ── Política de rede: somente LAN ────────────────────────────────────────────

def _parse_cidrs(allowed_subnets: Iterable[str] = ()) -> list:
    nets = []
    for item in allowed_subnets or ():
        item = str(item).strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError as e:
            raise SecurityError(f"Sub-rede inválida: {item}") from e
    return nets


def is_lan_address(host: str, allowed_subnets: Iterable[str] = ()) -> bool:
    """True se o host resolver exclusivamente para endereços da rede local."""
    host = str(host or "").strip()
    if not host or any(ch in host for ch in "/\\?#@ "):
        return False
    nets = _parse_cidrs(allowed_subnets)
    try:
        candidates = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            candidates = [ipaddress.ip_address(i[4][0]) for i in infos]
        except (OSError, ValueError):
            return False
    if not candidates:
        return False
    for ip in candidates:
        if any(ip in net for net in _BLOCKED_NETS):
            return False
        if nets:
            if not any(ip in net for net in nets):
                return False
        elif not (ip.is_private or ip.is_loopback or ip.is_link_local):
            return False
    return True


def validate_target(url_or_host: str, allowed_subnets: Iterable[str] = ()) -> str:
    """Valida um host ou URL RTSP/HTTP e devolve o host extraído."""
    text = str(url_or_host or "").strip()
    if not text:
        raise SecurityError("Endereço de câmera vazio.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise SecurityError("Endereço da câmera contém caracteres de controle.")
    if "://" in text:
        scheme = text.split("://", 1)[0].lower()
        if scheme not in ("rtsp", "rtsps", "http", "https"):
            raise SecurityError(f"Protocolo não permitido: {scheme}")
        rest = text.split("://", 1)[1]
        hostport = rest.rsplit("@", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    else:
        hostport = text.split("/", 1)[0]
    if not hostport:
        raise SecurityError("Host da câmera não informado.")
    # IPv6 entre colchetes
    if hostport.startswith("["):
        host = hostport[1:].split("]", 1)[0]
    else:
        host = hostport.split(":", 1)[0]
    if not is_lan_address(host, allowed_subnets):
        raise SecurityError(
            "Acesso bloqueado: apenas câmeras na rede local são permitidas."
        )
    return host


# ── Persistência atômica ─────────────────────────────────────────────────────

def _atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    _restrict_permissions(tmp)
    os.replace(tmp, path)
    _restrict_permissions(path)


def load_cameras(include_secrets: bool = False) -> list[dict]:
    if not CONFIG_PATH.exists():
        return []
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("cameras", []) if isinstance(data, dict) else []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        clean = dict(item)
        stored = clean.pop("password_enc", "")
        legacy = clean.pop("password", "")
        clean["password"] = _decrypt(str(stored or legacy))
        if not include_secrets:
            clean.pop("password", None)
        out.append(clean)
    return out


def save_cameras(cameras: Iterable[dict]) -> None:
    stored = []
    for cam in cameras:
        if not isinstance(cam, dict):
            continue
        item = dict(cam)
        pw = str(item.pop("password", "") or "")
        item["password_enc"] = _encrypt(pw) if pw else ""
        stored.append(item)
    _atomic_json(CONFIG_PATH, {"version": 1, "cameras": stored})


def public_cameras() -> list[dict]:
    """Lista segura para UI/modelo: nunca contém senha nem URL com credencial."""
    out = []
    for cam in load_cameras():
        item = {k: v for k, v in cam.items()
                if k not in ("password", "password_enc", "url")}
        out.append(item)
    return out


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "sim")
    return bool(value)


def _normalize(cam: dict) -> dict:
    kind = str(cam.get("kind", "ip")).strip().lower()
    if kind not in KINDS:
        raise SecurityError(f"Tipo de câmera inválido: {kind}")
    raw_url = str(cam.get("url", "") or "").strip()
    host = str(cam.get("host", "") or "").strip()
    allowed = cam.get("allowed_subnets") or ()
    if raw_url:
        host = validate_target(raw_url, allowed)
    elif host:
        validate_target(host, allowed)
    else:
        raise SecurityError("Informe um IP/host ou endereço RTSP.")
    port = int(cam.get("port") or (554 if kind in ("rtsp", "onvif") else 80))
    if not (1 <= port <= 65535):
        raise SecurityError("Porta inválida.")
    return {
        "id": str(cam.get("id") or uuid.uuid4().hex[:12]),
        "name": str(cam.get("name") or f"Câmera {host}").strip()[:60],
        "kind": kind,
        "host": host,
        "port": port,
        "path": str(cam.get("path") or "/stream").strip(),
        "url": raw_url,
        "username": str(cam.get("username") or "").strip(),
        "password": str(cam.get("password") or ""),
        "enabled": _as_bool(cam.get("enabled", False)),
        "detect_motion": _as_bool(cam.get("detect_motion", True)),
        "detect_person": _as_bool(cam.get("detect_person", True)),
        "cooldown_s": float(cam.get("cooldown_s") or _DEFAULT_COOLDOWN),
        "allowed_subnets": list(allowed or []),
    }


def add_camera(**fields) -> dict:
    cams = load_cameras(include_secrets=True)
    cam = _normalize(fields)
    if any(c["id"] == cam["id"] for c in cams):
        cam["id"] = uuid.uuid4().hex[:12]
    cams.append(cam)
    save_cameras(cams)
    return {k: v for k, v in cam.items() if k != "password"}


def update_camera(camera_id: str, **fields) -> dict:
    cams = load_cameras(include_secrets=True)
    for i, cam in enumerate(cams):
        if cam["id"] == str(camera_id):
            merged = dict(cam)
            merged.update(fields)
            norm = _normalize(merged)
            cams[i] = norm
            save_cameras(cams)
            return {k: v for k, v in norm.items() if k != "password"}
    raise KeyError(f"Câmera não encontrada: {camera_id}")


def remove_camera(camera_id: str) -> bool:
    cams = load_cameras(include_secrets=True)
    kept = [c for c in cams if c["id"] != str(camera_id)]
    if len(kept) == len(cams):
        return False
    save_cameras(kept)
    return True


def camera_url(cam: dict) -> str:
    """Monta URL de captura; credenciais ficam apenas em memória."""
    raw = str(cam.get("url") or "").strip()
    if not raw:
        scheme = "http" if str(cam.get("kind")) == "ip" else "rtsp"
        raw = f"{scheme}://{cam['host']}:{int(cam.get('port') or 554)}{cam.get('path') or '/stream'}"
    user = str(cam.get("username") or "")
    pw = str(cam.get("password") or "")
    if user and "://" in raw and "@" not in raw.split("://", 1)[1].split("/", 1)[0]:
        from urllib.parse import quote
        auth = quote(user, safe="")
        if pw:
            auth += ":" + quote(pw, safe="")
        head, tail = raw.split("://", 1)
        raw = f"{head}://{auth}@{tail}"
    return raw


# ── Descoberta ONVIF (WS-Discovery via UDP, sem dependências extras) ─────────

_PROBE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Envelope xmlns="http://www.w3.org/2003/05/soap-envelope"
          xmlns:a="http://www.w3.org/2005/08/addressing"
          xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
  <Header>
    <a:Action mustUnderstand="1">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action>
    <a:MessageID>urn:uuid:{uid}</a:MessageID>
    <a:To mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>
  </Header>
  <Body><d:Probe/></Body>
</Envelope>"""


def parse_probe_matches(xml_text: str) -> list[dict]:
    """Extrai endereços de dispositivos de uma resposta WS-Discovery ProbeMatches."""
    found = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return found
    for elem in root.iter():
        ctag = elem.tag.rsplit("}", 1)[-1]
        text = (elem.text or "").strip()
        if not text:
            continue
        if ctag in ("Address", "XAddr", "XAddrs"):
            for addr in text.split():
                try:
                    host = validate_target(addr)
                except SecurityError:
                    continue
                if all(x["host"] != host for x in found):
                    found.append({"host": host, "onvif_url": addr, "kind": "onvif"})
    return found


def discover_onvif(timeout: float = 2.0,
                   allowed_subnets: Iterable[str] = ()) -> list[dict]:
    """Descobre câmeras ONVIF na LAN por WS-Discovery multicast (opt-in)."""
    nets = _parse_cidrs(allowed_subnets)
    packet = _PROBE_XML.format(uid=uuid.uuid4()).encode("utf-8")
    results: list[dict] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(max(0.2, float(timeout)))
        sock.sendto(packet, (_ONVIF_MULTICAST, _ONVIF_PORT))
        deadline = time.monotonic() + max(0.2, float(timeout))
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                break
            if not is_lan_address(addr[0], nets):
                continue
            for item in parse_probe_matches(data.decode("utf-8", "replace")):
                if not is_lan_address(item["host"], nets):
                    continue
                if all(x["host"] != item["host"] for x in results):
                    results.append(item)
    except OSError:
        return results
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return results


# ── Captura com OpenCV (lazy, CPU-first, aceleração opcional) ────────────────

def hardware_info() -> dict:
    """Relata backend e aceleração disponível sem exigir GPU."""
    try:
        import cv2
    except ImportError:
        return {"opencv": False, "cuda": False, "backend": "none"}
    cuda = False
    try:
        cuda = cv2.cuda.getCudaEnabledDeviceCount() > 0
    except Exception:
        pass
    return {
        "opencv": True,
        "cuda": cuda,
        "backend": "CUDA (opcional)" if cuda else "CPU (OpenCV)",
        "version": getattr(cv2, "__version__", ""),
    }


def _open_capture(url: str, open_timeout_ms: int = 5000, read_timeout_ms: int = 5000):
    """Abre o stream com timeouts explícitos para não travar em RTSP offline.

    OpenCV aceita ``CAP_PROP_OPEN_TIMEOUT_MSEC`` / ``READ_TIMEOUT_MSEC`` no
    backend FFmpeg; câmeras inacessíveis falham em vez de bloquear a thread.
    """
    import cv2
    timeout_ms = max(250, min(60000, int(open_timeout_ms)))
    read_ms = max(250, min(60000, int(read_timeout_ms)))
    # Windows MSMF/DSHOW backends ignore FFmpeg's network timeouts; network
    # streams go straight to FFmpeg with bounded open/read timeouts.
    is_network = url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://"))
    prefer = () if is_network else (
        (cv2.CAP_MSMF, cv2.CAP_DSHOW) if os.name == "nt" else ())
    for api in prefer:
        try:
            cap = cv2.VideoCapture(url, api)
            if cap.isOpened():
                return cap
            cap.release()
        except Exception:
            pass
    # RTSP sobre TCP evita perda de frames em Wi-Fi; não afeta webcam local.
    if url.lower().startswith("rtsp://"):
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
    params = []
    open_prop = getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None)
    read_prop = getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)
    if open_prop is not None:
        params.extend([open_prop, timeout_ms])
    if read_prop is not None:
        params.extend([read_prop, read_ms])
    backend = getattr(cv2, "CAP_FFMPEG", 0)
    if params:
        try:
            return cv2.VideoCapture(url, backend, params)
        except (TypeError, ValueError):
            pass
    return cv2.VideoCapture(url)


def test_camera(cam: dict, timeout: float = 3.0) -> dict:
    """Testa conexão e captura de 1 frame. Nunca devolve URL nem senha."""
    import cv2
    validate_target(cam.get("url") or cam.get("host") or "", cam.get("allowed_subnets"))
    url = camera_url(cam)
    limit_ms = max(250, min(60000, int(float(timeout) * 1000)))
    started = time.monotonic()
    cap = None
    try:
        cap = _open_capture(url, limit_ms, limit_ms)
        if not cap.isOpened():
            return {"ok": False, "error": "Não foi possível abrir o fluxo da câmera."}
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = cap.read()
        if not ok or frame is None:
            return {"ok": False, "error": "Câmera aberta, mas sem imagem (verifique RTSP/usuário)."}
        if (time.monotonic() - started) > float(timeout) + 0.5:
            return {"ok": False, "error": "Tempo limite excedido ao aguardar a câmera."}
        return {
            "ok": True,
            "width": int(frame.shape[1]),
            "height": int(frame.shape[0]),
            "fps": round(float(cap.get(cv2.CAP_PROP_FPS) or 0), 1),
            "latency_ms": int((time.monotonic() - started) * 1000),
            "backend": hardware_info()["backend"],
            "error": "",
        }
    except Exception as e:
        return {"ok": False, "error": redact(str(e), [str(cam.get("password") or "")])}
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


def capture_snapshot(cam: dict, save: bool = True) -> tuple[Optional[bytes], dict]:
    """Captura um JPEG; salva em JarvisSecurity/ somente se save=True."""
    url = camera_url(cam)
    cap = None
    try:
        cap = _open_capture(url)
        if not cap.isOpened():
            return None, {"ok": False, "error": "Câmera indisponível."}
        ok, frame = cap.read()
        if not ok or frame is None:
            return None, {"ok": False, "error": "Sem imagem da câmera."}
        import cv2
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if not ok:
            return None, {"ok": False, "error": "Falha ao codificar imagem."}
        data = buf.tobytes()
        path = ""
        if save:
            SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(cam.get("id") or "cam"))[:24]
            path = str(SNAPSHOT_DIR / f"{safe}_{int(time.time())}.jpg")
            Path(path).write_bytes(data)
            _restrict_permissions(Path(path))
        return data, {"ok": True, "width": int(frame.shape[1]),
                      "height": int(frame.shape[0]), "path": path}
    except Exception as e:
        return None, {"ok": False, "error": redact(str(e), [str(cam.get("password") or "")])}
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


# ── Detecção leve de eventos ─────────────────────────────────────────────────

@dataclass
class _CameraState:
    subtractor: object = None
    hog: object = None
    warmup: int = 0
    last_person_check: float = 0.0
    last_event: dict = field(default_factory=dict)
    last_seen: float = 0.0


class EventDetector:
    """MOG2 para movimento + HOG para pessoas — CPU leve, sem rede."""

    def __init__(self):
        self._states: dict[str, _CameraState] = {}

    def _state(self, camera_id: str) -> _CameraState:
        return self._states.setdefault(camera_id, _CameraState())

    def analyze(self, cam: dict, frame) -> list[dict]:
        import cv2
        import numpy as np
        st = self._state(str(cam.get("id")))
        small = cv2.resize(frame, (320, 240))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        now = time.time()
        events = []

        if cam.get("detect_motion", True):
            if st.subtractor is None:
                st.subtractor = cv2.createBackgroundSubtractorMOG2(
                    history=300, varThreshold=36, detectShadows=False)
            mask = st.subtractor.apply(gray)
            # MOG2's first frames are still building the background model and
            # flag the entire image as foreground; warm up before alerting.
            st.warmup += 1
            ratio = float(np.count_nonzero(mask) / mask.size)
            if st.warmup > 3 and ratio > 0.035 and self._allowed(cam, "motion"):
                events.append(self._make_event(cam, "motion", round(ratio, 3)))

        if cam.get("detect_person", True) and now - st.last_person_check >= 2.0:
            st.last_person_check = now
            if st.hog is None:
                st.hog = cv2.HOGDescriptor()
                st.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
            try:
                rects, _ = st.hog.detectMultiScale(
                    small, winStride=(8, 8), padding=(4, 4), scale=1.05)
                if len(rects) and self._allowed(cam, "person"):
                    events.append(self._make_event(cam, "person", len(rects)))
            except Exception:
                pass
        return events

    def _allowed(self, cam: dict, kind: str) -> bool:
        st = self._state(str(cam.get("id")))
        last = st.last_event.get(kind, 0.0)
        cooldown = float(cam.get("cooldown_s") or _DEFAULT_COOLDOWN)
        if time.time() - last < cooldown:
            return False
        st.last_event[kind] = time.time()
        return True

    @staticmethod
    def _make_event(cam: dict, kind: str, detail) -> dict:
        return {
            "id": uuid.uuid4().hex[:12],
            "camera_id": str(cam.get("id") or ""),
            "camera_name": str(cam.get("name") or ""),
            "kind": kind,
            "detail": detail,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ts": time.time(),
        }


def load_events(limit: int = 50) -> list[dict]:
    if not EVENTS_PATH.exists():
        return []
    try:
        data = json.loads(EVENTS_PATH.read_text(encoding="utf-8"))
        items = data.get("events", []) if isinstance(data, dict) else []
        return list(items)[-max(1, int(limit)):][::-1]
    except (OSError, ValueError):
        return []


def record_event(event: dict) -> dict:
    events = load_events(limit=MAX_EVENTS)
    clean = {k: v for k, v in event.items() if k not in ("password", "url", "password_enc")}
    clean.setdefault("id", uuid.uuid4().hex[:12])
    clean.setdefault("time", time.strftime("%Y-%m-%d %H:%M:%S"))
    events.insert(0, clean)
    _atomic_json(EVENTS_PATH, {"version": 1, "events": events[:MAX_EVENTS]})
    return clean


class ResidentialMonitor:
    """Thread de vigilância opt-in: só roda quando start() é chamado."""

    def __init__(self, on_event: Optional[Callable[[dict], None]] = None,
                 interval: float = 1.5):
        self.on_event = on_event
        self.interval = max(0.3, float(interval))
        self.detector = EventDetector()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._online: set[str] = set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="JarvisResidentialVision",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _emit(self, event: dict) -> None:
        try:
            record_event(event)
        except Exception:
            pass
        if self.on_event:
            try:
                self.on_event(event)
            except Exception:
                pass

    def _loop(self) -> None:
        cap = None
        current_id = ""
        try:
            while not self._stop.is_set():
                cams = [c for c in load_cameras(include_secrets=True) if c.get("enabled")]
                if not cams:
                    self._stop.wait(1.0)
                    continue
                for cam in cams:
                    if self._stop.is_set():
                        break
                    cid = str(cam["id"])
                    try:
                        validate_target(cam.get("url") or cam["host"],
                                        cam.get("allowed_subnets"))
                        if current_id != cid:
                            if cap is not None:
                                cap.release()
                            cap = _open_capture(camera_url(cam))
                            current_id = cid
                        ok, frame = (cap.read() if cap is not None and cap.isOpened()
                                     else (False, None))
                    except Exception:
                        ok, frame = False, None
                    if not ok or frame is None:
                        if cid in self._online:
                            self._online.discard(cid)
                            self._emit({"camera_id": cid,
                                        "camera_name": cam.get("name", ""),
                                        "kind": "connection_lost", "detail": ""})
                        if cap is not None:
                            cap.release()
                            cap = None
                            current_id = ""
                        continue
                    if cid not in self._online:
                        self._online.add(cid)
                        self._emit({"camera_id": cid,
                                    "camera_name": cam.get("name", ""),
                                    "kind": "connection_restored", "detail": ""})
                    for event in self.detector.analyze(cam, frame):
                        self._emit(event)
                    self._stop.wait(self.interval)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
