"""
core/residential_vision.py - Visão e Segurança Residencial para câmeras Wi-Fi/IP.

Independente do HUD e do webcam local: cadastra câmeras da rede local por IP,
RTSP ou descoberta ONVIF, testa conexão, captura snapshots e detecta eventos
(movimento e pessoas) com processamento leve em CPU (OpenCV HOG + MOG2), sem
depender de GPU ou de modelos locais pesados.

Segurança por desenho (opt-in):
  * Nenhuma câmera é conectada sem cadastro explícito; o monitor fica DESLIGADO
    por padrão.
  * Apenas endereços da rede local (privados/loopback, ou subnets permitidas
    explicitamente) são aceitos; endereços não especificados, multicast,
    link-local/metadados e IPv4-mapped IPv6 são bloqueados antes da conexão.
  * O hostname é resolvido uma única vez e o IP validado é "pinado" na URL
    entregue ao OpenCV, impedindo DNS rebinding entre validação e abertura.
  * Senhas e tokens de URL são cifrados em repouso (Fernet ou DPAPI no Windows)
    e nunca entram em logs, mensagens de erro ou na lista devolvida à interface.
  * Arquivos de configuração e snapshots são ignorados pelo git.

Uso típico:
    from core import residential_vision as rv
    rv.add_camera(name="Portão", kind="ip", host="192.168.1.50",
                  username="admin", password="...")
    rv.test_camera(rv.load_cameras()[0])
    monitor = rv.ResidentialMonitor.shared()
    monitor.start()
"""
from __future__ import annotations

import base64
import concurrent.futures
import ipaddress
import json
from collections import deque
import os
import re
import socket
import struct
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
CONFIG_PATH = CONFIG_DIR / "residential_cameras.json"
KEY_PATH = CONFIG_DIR / ".residential_key"
EVENTS_PATH = CONFIG_DIR / "residential_events.json"
SNAPSHOT_DIR = BASE_DIR / "JarvisSecurity"
RECORDINGS_DIR = SNAPSHOT_DIR / "recordings"

KINDS = ("ip", "rtsp", "onvif")
EVENT_KINDS = ("motion", "person", "connection_lost", "connection_restored",
               "persistence_error")
MAX_EVENTS = 200
_DEFAULT_COOLDOWN = 30.0
_SEGMENT_SECONDS = 300.0
_RETENTION_DAYS = 7
_RETENTION_MAX_GB = 10.0
_ONVIF_MULTICAST = "239.255.255.250"
_ONVIF_PORT = 3702
_IO_LOCK = threading.RLock()

# Hub de frames recentes por câmera (fonte única parcial: live -> monitor)
_FRAME_HUB: dict[str, dict] = {}
_FRAME_HUB_LOCK = threading.Lock()


def publish_frame(camera_id: str, jpeg: bytes = b"", bgr=None) -> None:
    if not camera_id:
        return
    with _FRAME_HUB_LOCK:
        _FRAME_HUB[str(camera_id)] = {
            "jpeg": bytes(jpeg) if jpeg else b"",
            "bgr": bgr,
            "ts": time.monotonic(),
        }


def get_latest_frame(camera_id: str, max_age_s: float = 2.0):
    with _FRAME_HUB_LOCK:
        item = dict(_FRAME_HUB.get(str(camera_id)) or {})
    if not item:
        return None
    if time.monotonic() - float(item.get("ts") or 0.0) > max_age_s:
        return None
    return item


# Sub-redes reservadas que nunca devem ser alvo de câmera, mesmo quando o
# usuário libera uma CIDR customizada (metadados de cloud, link-local,
# broadcast, multicast, NAT64 e intervalos não alocáveis).
_BLOCKED_NETS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "0.0.0.0/8", "169.254.0.0/16", "100.100.100.200/32",
    "192.0.0.0/24", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4",
    "255.255.255.255/32",
    "::/128", "64:ff9b::/96", "fe80::/10", "ff00::/8",
))

_SECRET_QUERY_WORDS = (
    "pass", "pwd", "token", "key", "secret", "auth", "sig", "session",
    "credential",
)
_SECRET_FIELD_KEYS = frozenset((
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "authorization", "credential", "private_key", "access_key", "url",
    "url_enc",
))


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


def _unique_tmp(path: Path) -> Path:
    """Arquivo temporário único na mesma pasta, para escritas concorrentes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    return Path(name)


def _machine_key() -> bytes:
    with _IO_LOCK:
        if not KEY_PATH.exists():
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            key = os.urandom(32)
            tmp = _unique_tmp(KEY_PATH)
            try:
                tmp.write_bytes(key)
                _restrict_permissions(tmp)
                os.replace(tmp, KEY_PATH)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        return KEY_PATH.read_bytes()


def _encrypt(secret: str) -> str:
    """Cifra uma senha ou URL sensível. Fernet (cryptography) ou DPAPI no Windows."""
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
            try:
                blob = ctypes.string_at(dst.pbData, dst.cbData)
            finally:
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
            try:
                return ctypes.string_at(dst.pbData, dst.cbData).decode("utf-8")
            finally:
                crypt32.CryptFreeBlob.argtypes = [ctypes.POINTER(_DATA_BLOB)]
                crypt32.CryptFreeBlob(ctypes.byref(dst))
    except Exception:
        return ""
    # Formato legado (não cifrado) — aceito somente na leitura para migrar.
    return stored


_URI_RE = re.compile(
    r"(?P<scheme>rtsp|rtsps|http|https)://(?P<auth>[^\s/@]+@)?"
    r"(?P<host>[^\s/?#]+)(?:/[^\s?#]*)?(?:\?[^\s#]*)?",
    re.IGNORECASE,
)
_SECRET_KV_RE = re.compile(
    r'(?P<key>[\'"]?(?:password|passwd|pwd|secret|token|api[_-]?key|'
    r'authorization|credential|private_key|access_key)[\'"]?\s*[:=]\s*)'
    r'(?P<val>"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s,;&}\]]+)',
    re.IGNORECASE,
)


def _known_secrets() -> list[str]:
    try:
        return [c.get("password", "") for c in load_cameras(include_secrets=True)
                if c.get("password")]
    except Exception:
        return []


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

    out = _URI_RE.sub(_clean_uri, out)

    def _scrub_kv(match: re.Match) -> str:
        val = match.group("val")
        q = val[0] if val[:1] in ('"', "'") else ""
        return match.group("key") + (q + "***" + q if q else "***")

    return _SECRET_KV_RE.sub(_scrub_kv, out)


def sanitize(obj, secrets: Iterable[str] = ()):
    """Devolve uma cópia segura para logs (dicts, listas e strings)."""
    if isinstance(obj, dict):
        return {k: ("***" if str(k).lower() in _SECRET_FIELD_KEYS
                    else sanitize(v, secrets)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v, secrets) for v in obj]
    if isinstance(obj, str):
        return redact(obj, secrets)
    return obj


# ── Separação de credenciais embutidas na URL ────────────────────────────────

def _has_secret_query(url: str) -> bool:
    try:
        parts = urlsplit(str(url or ""))
        if parts.scheme.lower() not in ("rtsp", "rtsps", "http", "https"):
            return False
        return any(any(w in k.lower() for w in _SECRET_QUERY_WORDS)
                   for k, _ in parse_qsl(parts.query, keep_blank_values=True))
    except ValueError:
        return False


def _split_url(raw: str) -> tuple[str, str, str, bool]:
    """Separa userinfo e query sensível de uma URL; devolve (limpa, user, pw, tem_segredo)."""
    text = str(raw or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return text, "", "", False
    if parts.scheme.lower() not in ("rtsp", "rtsps", "http", "https"):
        return text, "", "", False
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in query_pairs
            if not any(w in k.lower() for w in _SECRET_QUERY_WORDS)]
    netloc = parts.netloc.rsplit("@", 1)[-1]
    clean = urlunsplit((parts.scheme, netloc, parts.path,
                        urlencode(kept), parts.fragment))
    had_secrets = bool(parts.username is not None or parts.password is not None
                       or len(kept) != len(query_pairs))
    return clean, user, password, had_secrets


def _strip_userinfo(raw: str) -> str:
    """Remove apenas userinfo, preservando caminho e query (inclusive tokens)."""
    text = str(raw or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if parts.scheme.lower() not in ("rtsp", "rtsps", "http", "https"):
        return text
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _replace_host(url: str, pinned_ip: str) -> str:
    """Substitui o host da URL pelo IP validado, mantendo porta/userinfo/path/query."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return url
    if parts.scheme.lower() not in ("rtsp", "rtsps", "http", "https"):
        return url
    host = str(pinned_ip or "").strip()
    if not host:
        return url
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = parts.netloc
    userinfo = ""
    if "@" in netloc:
        userinfo, netloc = netloc.rsplit("@", 1)
        userinfo += "@"
    port = ""
    if netloc.startswith("["):
        rest = netloc.split("]", 1)[1]
        if rest.startswith(":"):
            port = rest
    elif ":" in netloc:
        port = netloc[netloc.rfind(":"):]
    return urlunsplit((parts.scheme, userinfo + host + port,
                       parts.path, parts.query, parts.fragment))


# ── Política de rede: somente LAN, IP pinado ─────────────────────────────────

def _parse_cidrs(allowed_subnets: Iterable = ()) -> list:
    nets = []
    for item in allowed_subnets or ():
        if isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
            nets.append(item)
            continue
        item = str(item).strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError as e:
            raise SecurityError(f"Sub-rede inválida: {item}") from e
    return nets


def _is_safe_ip(ip, nets=()) -> bool:
    """Aplica a política LAN a um endereço já normalizado (sem IPv4-mapped)."""
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        return False
    if any(ip in blocked for blocked in _BLOCKED_NETS):
        return False
    if nets:
        return any(ip in net for net in nets)
    return ip.is_private or ip.is_loopback


def _resolve_pinned(host: str, nets=()) -> str:
    """Resolve o host uma vez e devolve o IP validado que deve ser conectado."""
    host = str(host or "").strip()
    if not host or any(ch in host for ch in "/\\?#@ "):
        raise SecurityError(
            "Acesso bloqueado: apenas câmeras na rede local são permitidas."
        )
    try:
        candidates = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            candidates = [ipaddress.ip_address(i[4][0]) for i in infos]
        except (OSError, ValueError) as e:
            raise SecurityError("Não foi possível resolver o host da câmera.") from e
    pinned = None
    for raw_ip in candidates:
        ip = getattr(raw_ip, "ipv4_mapped", None) or raw_ip
        if not _is_safe_ip(ip, nets):
            raise SecurityError(
                "Acesso bloqueado: apenas câmeras na rede local são permitidas."
            )
        if pinned is None:
            pinned = ip
        elif ip != pinned:
            raise SecurityError(
                "Acesso bloqueado: o host resolve para múltiplos endereços."
            )
    if pinned is None:
        raise SecurityError(
            "Acesso bloqueado: apenas câmeras na rede local são permitidas."
        )
    return str(pinned)


def is_lan_address(host: str, allowed_subnets: Iterable = ()) -> bool:
    """True se o host resolver exclusivamente para um IP da rede local."""
    try:
        _resolve_pinned(host, _parse_cidrs(allowed_subnets))
        return True
    except SecurityError:
        return False


def validate_target(url_or_host: str, allowed_subnets: Iterable = ()) -> str:
    """Valida host/URL RTSP/HTTP e devolve o IP validado (pinado) para conexão."""
    text = str(url_or_host or "").strip()
    if not text:
        raise SecurityError("Endereço de câmera vazio.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise SecurityError("Endereço da câmera contém caracteres de controle.")
    nets = _parse_cidrs(allowed_subnets)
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
    if hostport.startswith("["):
        host = hostport[1:].split("]", 1)[0]
    elif hostport.count(":") > 1:
        host = hostport  # IPv6 literal sem colchetes (sem porta)
    else:
        host = hostport.split(":", 1)[0]
    return _resolve_pinned(host, nets)


# ── Persistência atômica ─────────────────────────────────────────────────────

def _atomic_json(path: Path, data) -> None:
    with _IO_LOCK:
        tmp = _unique_tmp(path)
        try:
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                           encoding="utf-8")
            _restrict_permissions(tmp)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    _restrict_permissions(path)


def load_cameras(include_secrets: bool = False) -> list[dict]:
    """Lê câmeras, migrando configurações legadas com URL/password em claro."""
    with _IO_LOCK:
        if not CONFIG_PATH.exists():
            return []
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("cameras", []) if isinstance(data, dict) else []
        version = data.get("version", 1) if isinstance(data, dict) else 1
        out = []
        migrated = False
        for item in items:
            if not isinstance(item, dict):
                continue
            clean = dict(item)
            stored_url_enc = str(clean.pop("url_enc", "") or "")
            stored = str(clean.pop("password_enc", "") or "")
            legacy_pw = clean.pop("password", "")
            pw = _decrypt(stored or str(legacy_pw or ""))
            raw_url = _decrypt(stored_url_enc) if stored_url_enc \
                else str(clean.get("url") or "")
            clean_url, u, p, had_query = _split_url(raw_url)
            allowed = clean.get("allowed_subnets") or ()
            legacy_sign = (
                version < 2
                or (bool(legacy_pw) and not str(legacy_pw).startswith(("fernet:", "dpapi:")))
                or (bool(stored) and not stored.startswith(("fernet:", "dpapi:")))
                or "@" in str(clean.get("url") or "")
                or (had_query and not stored_url_enc)
            )
            if legacy_sign:
                migrated = True
                try:
                    pinned = validate_target(clean_url or clean.get("host", ""),
                                             allowed)
                    clean["host"] = pinned
                    if clean_url:
                        clean["url"] = _replace_host(clean_url, pinned)
                except SecurityError:
                    pass
                clean["username"] = clean.get("username") or u
                if not pw and p:
                    pw = p
                clean["password_enc"] = _encrypt(pw) if pw else ""
                secret_base = _strip_userinfo(raw_url)
                clean["url_enc"] = (_encrypt(secret_base)
                                    if _has_secret_query(secret_base) else "")
            else:
                clean["password_enc"] = stored
                clean["url_enc"] = stored_url_enc
            clean["password"] = pw
            if not include_secrets:
                clean.pop("password", None)
                clean["url"] = _split_url(clean.get("url", ""))[0]
            out.append(clean)
        if migrated:
            _atomic_json(CONFIG_PATH, {"version": 2, "cameras": out})
        return out


def save_cameras(cameras: Iterable[dict]) -> None:
    """Grava apenas URL sanitizada/pinada; senha e query sensível cifradas."""
    with _IO_LOCK:
        stored = []
        for cam in cameras:
            if not isinstance(cam, dict):
                continue
            item = dict(cam)
            pw = str(item.pop("password", "") or "")
            raw_url = str(item.get("url") or "").strip()
            enc = str(item.get("url_enc") or "").strip()
            secret_url = _decrypt(enc) if enc else raw_url
            clean_url, u, p, _ = _split_url(raw_url)
            user = str(item.get("username") or "").strip() or u
            if not pw and p:
                pw = p
            item["username"] = user
            item["password_enc"] = _encrypt(pw) if pw else ""
            item["url"] = clean_url
            # Só a query sensível precisa de envelope cifrado à parte; userinfo
            # já foi separada para username/password_enc.
            secret_base = _strip_userinfo(secret_url)
            if _has_secret_query(secret_base):
                item["url_enc"] = _encrypt(secret_base)
            else:
                item["url_enc"] = ""
            stored.append(item)
        _atomic_json(CONFIG_PATH, {"version": 2, "cameras": stored})


def public_cameras() -> list[dict]:
    """Lista segura para UI/modelo: nunca contém senha nem URL com credencial."""
    out = []
    for cam in load_cameras():
        item = {k: v for k, v in cam.items()
                if k not in ("password", "password_enc", "url", "url_enc")}
        out.append(item)
    return out


def _onvif_serial(host: str, timeout: float = 1.2) -> str:
    """Best-effort ONVIF GetDeviceInformation serial for a LAN camera host."""
    body = (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
        '<s:Body><tds:GetDeviceInformation xmlns:tds="http://www.onvif.org/ver10/device/wsdl"/>'
        '</s:Body></s:Envelope>'
    )
    for port in (8899, 80):
        try:
            req = urllib.request.Request(
                f"http://{host}:{port}/onvif/device_service",
                data=body.encode(),
                headers={"Content-Type": "application/soap+xml; charset=utf-8"},
            )
            txt = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
            m = re.search(r"<(?:\w+:)?SerialNumber>([^<]+)", txt)
            if m:
                return m.group(1).strip()
        except Exception:
            continue
    return ""


def resolve_camera_hosts_by_serial(timeout: float = 0.35, scan_timeout: float = 1.2) -> list[dict]:
    """Rebind camera hosts by ONVIF serial when DHCP changes IPs.

    Only cameras with a stored ``serial`` are considered. The scan is LAN-only
    and best-effort; failures never raise and never overwrite names/credentials.
    """
    cams = load_cameras(include_secrets=True)
    targets = [c for c in cams if str(c.get("serial") or "").strip()]
    if not targets:
        return cams
    # Quick pass: if current host already matches serial, keep it.
    unresolved = []
    for cam in targets:
        serial = str(cam.get("serial") or "").strip()
        current = str(cam.get("host") or "").strip()
        if current and _onvif_serial(current, timeout=timeout) == serial:
            continue
        unresolved.append(cam)
    if not unresolved:
        return cams

    # Scan LAN hosts that expose ONVIF/camera ports.
    def _probe(i):
        ip = f"192.168.1.{i}"
        open_ports = set()
        for p in (8899, 554, 80, 34567):
            s = socket.socket()
            s.settimeout(timeout)
            try:
                s.connect((ip, p))
                open_ports.add(p)
            except Exception:
                pass
            finally:
                s.close()
        if open_ports:
            return (ip, open_ports)
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        candidates = [r for r in ex.map(_probe, range(2, 255)) if r]

    found = {}
    for ip, ports in candidates:
        serial = _onvif_serial(ip, timeout=scan_timeout)
        if not serial:
            continue
        prev = found.get(serial)
        # Prefer the IP that also exposes RTSP 554 (actual stream endpoint).
        score = (1 if 554 in ports else 0, 1 if 34567 in ports else 0)
        prev_score = prev[1] if prev else (-1, -1)
        if prev is None or score >= prev_score:
            found[serial] = (ip, score)
    found = {k: v[0] for k, v in found.items()}

    changed = False
    for cam in unresolved:
        serial = str(cam.get("serial") or "").strip()
        ip = found.get(serial)
        if ip and ip != cam.get("host"):
            cam["host"] = ip
            changed = True
    if changed:
        save_cameras(cams)
        cams = load_cameras(include_secrets=True)
    return cams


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
    enc = str(cam.get("url_enc") or "").strip()
    secret_url = _decrypt(enc) if enc else raw_url
    clean_url, u, p, _ = _split_url(raw_url)
    target = clean_url or host
    if not target:
        raise SecurityError("Informe um IP/host ou endereço RTSP.")
    pinned = validate_target(target, allowed)
    if clean_url:
        clean_url = _replace_host(clean_url, pinned)
    port = int(cam.get("port") or (554 if kind in ("rtsp", "onvif") else 80))
    if not (1 <= port <= 65535):
        raise SecurityError("Porta inválida.")
    username = str(cam.get("username") or u).strip()
    password = str(cam.get("password") or p)
    secret_base = _strip_userinfo(secret_url)
    return {
        "id": str(cam.get("id") or uuid.uuid4().hex[:12]),
        "name": str(cam.get("name") or f"Câmera {pinned}").strip()[:60],
        "kind": kind,
        "host": pinned,
        "port": port,
        "path": str(cam.get("path") or "/stream").strip(),
        "url": clean_url,
        "url_enc": _encrypt(secret_base) if _has_secret_query(secret_base) else "",
        "username": username,
        "password": password,
        "enabled": _as_bool(cam.get("enabled", False)),
        "detect_motion": _as_bool(cam.get("detect_motion", True)),
        "detect_person": _as_bool(cam.get("detect_person", True)),
        "cooldown_s": float(cam.get("cooldown_s") or _DEFAULT_COOLDOWN),
        "allowed_subnets": list(allowed or []),
    }


def add_camera(**fields) -> dict:
    with _IO_LOCK:
        cams = load_cameras(include_secrets=True)
        cam = _normalize(fields)
        if any(c["id"] == cam["id"] for c in cams):
            cam["id"] = uuid.uuid4().hex[:12]
        cams.append(cam)
        save_cameras(cams)
    return {k: v for k, v in cam.items()
            if k not in ("password", "url_enc")}


def update_camera(camera_id: str, **fields) -> dict:
    with _IO_LOCK:
        cams = load_cameras(include_secrets=True)
        for i, cam in enumerate(cams):
            if cam["id"] == str(camera_id):
                merged = dict(cam)
                merged.update(fields)
                norm = _normalize(merged)
                cams[i] = norm
                save_cameras(cams)
                return {k: v for k, v in norm.items()
                        if k not in ("password", "url_enc")}
    raise KeyError(f"Câmera não encontrada: {camera_id}")


def remove_camera(camera_id: str) -> bool:
    with _IO_LOCK:
        cams = load_cameras(include_secrets=True)
        kept = [c for c in cams if c["id"] != str(camera_id)]
        if len(kept) == len(cams):
            return False
        save_cameras(kept)
        return True


def set_monitoring(camera_id: Optional[str] = None, enabled: bool = True) -> int:
    """Ativa/desativa uma câmera específica (ou todas se camera_id=None)."""
    with _IO_LOCK:
        cams = load_cameras(include_secrets=True)
        changed = 0
        for cam in cams:
            if camera_id is not None and cam["id"] != str(camera_id):
                continue
            if bool(cam.get("enabled")) != bool(enabled):
                cam["enabled"] = bool(enabled)
                changed += 1
        if changed:
            save_cameras(cams)
        return changed


def camera_url(cam: dict) -> str:
    """Monta URL de captura com IP pinado; credenciais ficam apenas em memória."""
    raw = str(cam.get("url") or "").strip()
    enc = str(cam.get("url_enc") or "").strip()
    user = ""
    pw = ""
    if enc:
        decrypted = _decrypt(enc)
        if decrypted:
            raw = _strip_userinfo(decrypted)
            _, u, p, _ = _split_url(decrypted)
            user, pw = u, p
    elif raw:
        clean_url, u, p, _ = _split_url(raw)
        raw, user, pw = clean_url, u, p
    if raw:
        pinned = str(cam.get("host") or "").strip()
        raw = _replace_host(raw, pinned) if pinned else raw
    else:
        host = str(cam.get("host") or "").strip()
        default_port = 80 if str(cam.get("kind")) == "ip" else 554
        try:
            port = int(cam.get("port") or default_port)
        except (TypeError, ValueError):
            port = default_port
        # Porta 554 é RTSP padrão mesmo quando o registro foi salvo como
        # "IP / HTTP" — montar http://IP:554/stream sempre falha por timeout.
        scheme = "http" if str(cam.get("kind")) == "ip" and port != 554 else "rtsp"
        h = f"[{host}]" if ":" in host else host
        raw = f"{scheme}://{h}:{port}{cam.get('path') or '/stream'}"
    user = str(cam.get("username") or "") or user
    pw = str(cam.get("password") or "") or pw
    if user and "://" in raw and "@" not in raw.split("://", 1)[1].split("/", 1)[0]:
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
                   allowed_subnets: Iterable = ()) -> list[dict]:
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


def _open_capture(url: str, open_timeout_ms: int = 5000,
                  read_timeout_ms: int = 5000,
                  allowed_subnets: Iterable = ()):
    """Valida/pina o IP e abre o stream com timeouts para RTSP offline.

    A validação acontece imediatamente antes da abertura e o hostname é
    substituído pelo IP validado, fechando a janela de DNS rebinding. OpenCV
    aceita ``CAP_PROP_OPEN_TIMEOUT_MSEC`` / ``READ_TIMEOUT_MSEC`` no backend
    FFmpeg; câmeras inacessíveis falham em vez de bloquear a thread.
    """
    import cv2
    pinned = validate_target(url, allowed_subnets)
    url = _replace_host(url, pinned)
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
    url = camera_url(cam)
    validate_target(url, cam.get("allowed_subnets"))
    limit_ms = max(250, min(60000, int(float(timeout) * 1000)))
    started = time.monotonic()
    cap = None
    try:
        cap = _open_capture(url, limit_ms, limit_ms, cam.get("allowed_subnets"))
        if not cap.isOpened():
            return {"ok": False, "error": (
                "Não foi possível abrir o fluxo da câmera. Confira RTSP/HTTP, "
                "porta, caminho do stream e usuário/senha."
            )}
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
    """Captura um JPEG; valida a política LAN antes de abrir o stream."""
    url = camera_url(cam)
    allowed = cam.get("allowed_subnets")
    validate_target(url, allowed)
    cap = None
    try:
        cap = _open_capture(url, allowed_subnets=allowed)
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
            unique = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
            path = str(SNAPSHOT_DIR / f"{safe}_{unique}.jpg")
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
            # report spurious motion; skip the first few frames.
            st.warmup += 1
            ratio = float(np.count_nonzero(mask) / mask.size)
            if st.warmup > 3 and ratio > 0.035 and self._allowed(cam, "motion"):
                events.append(self._make_event(cam, "motion", round(ratio, 3)))

        if cam.get("detect_person", True) and now - st.last_person_check >= 4.0:
            st.last_person_check = now
            if st.hog is None:
                st.hog = cv2.HOGDescriptor()
                st.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
            try:
                rects, _ = st.hog.detectMultiScale(
                    small, winStride=(16, 16), padding=(4, 4), scale=1.1)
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
    """Eventos do mais recente para o mais antigo (lê também legados antigos)."""
    with _IO_LOCK:
        if not EVENTS_PATH.exists():
            return []
        try:
            data = json.loads(EVENTS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data.get("events", []) if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        items = [e for e in items if isinstance(e, dict)]
        items.sort(key=lambda e: float(e.get("ts") or 0.0), reverse=True)
        return items[:max(1, int(limit))]


def record_event(event: dict) -> dict:
    with _IO_LOCK:
        events = load_events(limit=MAX_EVENTS)
        clean = {k: v for k, v in event.items()
                 if k not in ("password", "url", "url_enc", "password_enc")}
        clean.setdefault("id", uuid.uuid4().hex[:12])
        clean.setdefault("time", time.strftime("%Y-%m-%d %H:%M:%S"))
        clean.setdefault("ts", time.time())
        events.insert(0, clean)
        _atomic_json(EVENTS_PATH, {"version": 2, "events": events[:MAX_EVENTS]})
        return clean


def update_event(event_id: str, patch: dict) -> Optional[dict]:
    """Atualiza um evento existente (ex.: anexar clip_path após gravação)."""
    if not event_id or not isinstance(patch, dict):
        return None
    with _IO_LOCK:
        events = load_events(limit=MAX_EVENTS)
        found = None
        for e in events:
            if str(e.get("id")) == str(event_id):
                for k, v in patch.items():
                    if k not in ("password", "url", "url_enc", "password_enc"):
                        e[k] = v
                found = e
                break
        if found is not None:
            _atomic_json(EVENTS_PATH, {"version": 2, "events": events[:MAX_EVENTS]})
        return found


def _recordings_root() -> Path:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    return RECORDINGS_DIR


def cleanup_recordings(max_age_days: int = _RETENTION_DAYS,
                       max_total_gb: float = _RETENTION_MAX_GB) -> dict:
    """Remove gravações/snapshots antigos ou acima do limite de disco (best-effort)."""
    root = SNAPSHOT_DIR
    if not root.exists():
        return {"deleted": 0, "freed_bytes": 0}
    now = time.time()
    max_age_s = max(1, int(max_age_days)) * 86400
    max_bytes = int(max(1.0, float(max_total_gb)) * 1024 * 1024 * 1024)
    files = []
    for path in root.rglob("*"):
        try:
            if not path.is_file():
                continue
            if path.suffix.lower() not in (".jpg", ".jpeg", ".mp4", ".tmp"):
                continue
            st = path.stat()
            # O FFmpeg mantém o segmento atual aberto durante a captura.
            # Não o inclua na limpeza por idade/limite de disco enquanto
            # seu mtime ainda está recente; isso evita remover um arquivo
            # ativo em sistemas que permitem unlink de arquivos abertos.
            active_grace = max(120.0, float(_SEGMENT_SECONDS) * 2.0)
            if path.parent.name.lower() == "recordings" and now - st.st_mtime < active_grace:
                continue
            files.append({"path": path, "mtime": st.st_mtime, "size": st.st_size})
        except Exception:
            continue
    deleted = 0
    freed = 0
    keep = []
    for f in files:
        age = now - float(f["mtime"])
        if age > max_age_s:
            try:
                f["path"].unlink()
                deleted += 1
                freed += int(f["size"])
            except Exception:
                pass
        else:
            keep.append(f)
    keep.sort(key=lambda x: x["mtime"])
    total = sum(int(f["size"]) for f in keep)
    while total > max_bytes and keep:
        f = keep.pop(0)
        try:
            f["path"].unlink()
            deleted += 1
            freed += int(f["size"])
            total -= int(f["size"])
        except Exception:
            continue
    return {"deleted": deleted, "freed_bytes": freed}


def find_recording_for_event(camera_id: str, ts: float, window_s: float = 600.0) -> str:
    """Best-effort: encontra segmento MP4 da câmera próximo ao timestamp do evento."""
    cid = str(camera_id or "")
    if not cid:
        return ""
    best = ""
    best_dist = None
    for rec in list_recordings(camera_id=cid, limit=200):
        mtime = float(rec.get("mtime") or 0.0)
        dist = abs(mtime - float(ts))
        if dist > window_s:
            continue
        if best_dist is None or dist < best_dist:
            best = str(rec.get("path") or "")
            best_dist = dist
    return best


def list_recordings(camera_id: str = "", limit: int = 100) -> list[dict]:
    """Lista segmentos/clipes recentes (mais novo primeiro)."""
    root = SNAPSHOT_DIR
    if not root.exists():
        return []
    items = []
    safe_cam = re.sub(r"[^a-zA-Z0-9_-]", "_", str(camera_id or ""))[:24]
    for path in root.rglob("*.mp4"):
        try:
            st = path.stat()
            name = path.name
            cid = ""
            # FFmpeg segmenta como <id>_YYYYMMDD_HHMMSS.mp4; os clipes
            # criados pelo monitor usam <id>_<epoch>_<6 hex>.mp4.
            # Aceitar os dois padrões mantém filtros e vínculo de eventos.
            patterns = (
                r"^([a-zA-Z0-9_-]+)_\d{8}_\d{6}\.mp4$",
                r"^([a-zA-Z0-9_-]+)_\d+_[a-f0-9]{6}\.mp4$",
            )
            for pattern in patterns:
                match = re.match(pattern, name, flags=re.IGNORECASE)
                if match:
                    cid = match.group(1)
                    break
            if safe_cam and cid != safe_cam:
                continue
            items.append({
                "path": str(path),
                "name": name,
                "camera_id": cid,
                "mtime": float(st.st_mtime),
                "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                "size": int(st.st_size),
                "kind": "segment" if str(path.parent.name) == "recordings" else "clip",
            })
        except Exception:
            continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items[:max(1, int(limit))]



def record_clip_from_frames(frames: list, cam_id: str = "cam", fps: float = 2.0) -> str:
    """Grava clipe MP4 a partir de frames já capturados (sem nova conexão RTSP)."""
    import cv2
    if not frames:
        return ""
    out = ""
    writer = None
    try:
        frame0 = frames[0]
        h, w = frame0.shape[:2]
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(cam_id or "cam"))[:24]
        unique = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
        out = str(SNAPSHOT_DIR / f"{safe}_{unique}.mp4")
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(out, fourcc, max(1.0, float(fps)), (w, h))
        if not writer.isOpened():
            return ""
        for frame in frames:
            if frame is None:
                continue
            try:
                if frame.shape[:2] != (h, w):
                    frame = cv2.resize(frame, (w, h))
            except Exception:
                pass
            writer.write(frame)
        try:
            _restrict_permissions(Path(out))
        except Exception:
            pass
        return out
    except Exception:
        try:
            if out and os.path.exists(out) and os.path.getsize(out) < 1024:
                os.remove(out)
        except Exception:
            pass
        return ""
    finally:
        try:
            if writer is not None:
                writer.release()
        except Exception:
            pass

class _SegmentRecorder:
    """Grava segmentos contínuos reutilizando frames já lidos pelo monitor."""

    def __init__(self):
        self._writers: dict[str, dict] = {}

    def close(self, camera_id: str = ""):
        ids = [camera_id] if camera_id else list(self._writers.keys())
        for cid in ids:
            entry = self._writers.pop(cid, None)
            if not entry:
                continue
            writer = entry.get("writer")
            try:
                if writer is not None:
                    writer.release()
            except Exception:
                pass

    def close_all(self):
        self.close("")

    def write(self, cam: dict, frame, fps: float = 5.0):
        import cv2
        cid = str(cam.get("id") or "")
        if not cid or frame is None:
            return
        now = time.monotonic()
        entry = self._writers.get(cid)
        if entry and (now - float(entry.get("started", 0.0))) >= _SEGMENT_SECONDS:
            self.close(cid)
            entry = None
        if entry is None:
            _recordings_root()
            safe = re.sub(r"[^a-zA-Z0-9_-]", "_", cid)[:24]
            unique = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
            out = str(RECORDINGS_DIR / f"{safe}_{unique}.mp4")
            h, w = frame.shape[:2]
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(out, fourcc, max(1.0, float(fps)), (w, h))
            if not writer.isOpened():
                try:
                    writer.release()
                except Exception:
                    pass
                return
            entry = {"writer": writer, "path": out, "started": now, "last": 0.0}
            self._writers[cid] = entry
        interval = 1.0 / max(1.0, float(fps))
        if now - float(entry.get("last", 0.0)) < interval:
            return
        try:
            entry["writer"].write(frame)
            entry["last"] = now
        except Exception:
            self.close(cid)


def record_clip(cam: dict, seconds: float = 6.0, fps: float = 6.0) -> str:
    """Grava um clipe MP4 curto da câmera (best-effort, vídeo sem áudio)."""
    import cv2
    url = camera_url(cam)
    allowed = cam.get("allowed_subnets")
    validate_target(url, allowed)
    cap = None
    writer = None
    out = ""
    try:
        cap = _open_capture(url, 5000, 5000, allowed_subnets=allowed)
        if cap is None or not cap.isOpened():
            return ""
        ok, frame = cap.read()
        if not ok or frame is None:
            return ""
        h, w = frame.shape[:2]
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(cam.get("id") or "cam"))[:24]
        unique = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
        out = str(SNAPSHOT_DIR / f"{safe}_{unique}.mp4")
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(out, fourcc, max(1.0, float(fps)), (w, h))
        if not writer.isOpened():
            return ""
        deadline = time.monotonic() + max(2.0, min(30.0, float(seconds)))
        next_t = 0.0
        interval = 1.0 / max(1.0, float(fps))
        while time.monotonic() < deadline:
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.1)
                continue
            now = time.monotonic()
            if now < next_t:
                time.sleep(min(0.05, next_t - now))
                continue
            writer.write(frame)
            next_t = now + interval
        try:
            _restrict_permissions(Path(out))
        except Exception:
            pass
        return out
    except Exception:
        try:
            if out and os.path.exists(out) and os.path.getsize(out) < 1024:
                os.remove(out)
        except Exception:
            pass
        return ""
    finally:
        try:
            if writer is not None:
                writer.release()
        except Exception:
            pass
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


class ResidentialMonitor:
    """Thread única de vigilância opt-in, compartilhada entre HUD e plugin."""

    _shared_instance = None
    _shared_lock = threading.Lock()

    @classmethod
    def shared(cls, on_event: Optional[Callable[[dict], None]] = None,
               interval: float = 1.5) -> "ResidentialMonitor":
        """Instância única do processo; HUD e plugin sempre usam a mesma."""
        with cls._shared_lock:
            if cls._shared_instance is None:
                cls._shared_instance = cls(on_event=on_event, interval=interval)
            elif on_event is not None:
                cls._shared_instance.add_listener(on_event)
            return cls._shared_instance

    def __init__(self, on_event: Optional[Callable[[dict], None]] = None,
                 interval: float = 1.5):
        self.interval = max(0.3, float(interval))
        self.detector = EventDetector()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._paused_ack = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._online: set[str] = set()
        self._listeners: list[Callable[[dict], None]] = []
        self._captures: dict[str, dict] = {}
        self._status: dict[str, dict] = {}
        self._ctrl_lock = threading.RLock()
        self._captures_lock = threading.RLock()
        if on_event is not None:
            self.add_listener(on_event)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def add_listener(self, cb: Callable[[dict], None]) -> None:
        with self._ctrl_lock:
            if cb is not None and cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[dict], None]) -> None:
        with self._ctrl_lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def camera_status(self) -> dict[str, dict]:
        """Estado atual (online/offline/retry) de cada câmera monitorada."""
        with self._captures_lock:
            return dict(self._status)

    def start(self) -> None:
        with self._ctrl_lock:
            if self.running:
                return
            self._stop.clear()
            self._pause.clear()
            self._thread = threading.Thread(target=self._loop,
                                            name="JarvisResidentialVision",
                                            daemon=True)
            self._thread.start()

    def suspend(self) -> None:
        """Libera as capturas de vigilância enquanto uma câmera está ao vivo.

        Algumas câmeras iCSee aceitam apenas uma sessão RTSP por vez; manter a
        vigilância conectada ao mesmo tempo que o painel ao vivo provoca 401,
        queda de stream e até encerramento abrupto do decodificador. A liberação
        ocorre na própria thread do loop, evitando ``release()`` concorrente
        com ``cap.read()``.
        """
        self._pause.set()
        if not self.running:
            with self._captures_lock:
                for entry in self._captures.values():
                    self._release_entry(entry)
                    entry["cap"] = None
            self._paused_ack.set()
            return
        self._paused_ack.wait(timeout=20.0)

    def resume(self) -> None:
        self._paused_ack.clear()
        self._pause.clear()

    @property
    def suspended(self) -> bool:
        return self._pause.is_set()

    def stop(self) -> None:
        with self._ctrl_lock:
            self._stop.set()
            th = self._thread
        # Aguarda o loop liberar as capturas na própria thread (evita release
        # concorrente de decodificador FFmpeg). O timeout cobre o read timeout.
        if th and th.is_alive():
            th.join(timeout=8.0)
        if th is None or not th.is_alive():
            with self._captures_lock:
                for entry in self._captures.values():
                    self._release_entry(entry)
                self._captures.clear()
                self._status.clear()
            self._online.clear()

    @staticmethod
    def _release_entry(entry: dict) -> None:
        cap = entry.get("cap")
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        entry["cap"] = None

    def _emit(self, event: dict) -> dict:
        err = ""
        saved = event
        try:
            if event.get("kind") in ("motion", "person") and not event.get("recording_path"):
                try:
                    rp = find_recording_for_event(str(event.get("camera_id") or ""), float(event.get("ts") or time.time()))
                    if rp:
                        event["recording_path"] = rp
                except Exception:
                    pass
            saved = record_event(event)
            event.update(saved)
        except Exception as e:
            err = redact(str(e))
            print(f"[ResidentialVision] Falha ao salvar histórico: {err}")
        with self._ctrl_lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event)
            except Exception:
                pass
        if err:
            alert = {
                "camera_id": str(event.get("camera_id") or ""),
                "camera_name": str(event.get("camera_name") or "Histórico"),
                "kind": "persistence_error",
                "detail": err[:120],
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "ts": time.time(),
            }
            for cb in listeners:
                try:
                    cb(alert)
                except Exception:
                    pass
        return saved

    def _loop(self) -> None:
        recorder = _SegmentRecorder()
        last_cleanup = 0.0
        frame_buffers: dict[str, deque] = {}
        try:
            while not self._stop.is_set():
                if self._pause.is_set():
                    recorder.close_all()
                    with self._captures_lock:
                        for entry in self._captures.values():
                            self._release_entry(entry)
                            entry["cap"] = None
                    self._paused_ack.set()
                    self._pause.wait(self.interval)
                    continue
                now_mono = time.monotonic()
                if now_mono - last_cleanup > 300.0:
                    try:
                        cleanup_recordings()
                    except Exception:
                        pass
                    last_cleanup = now_mono
                with _IO_LOCK:
                    cams = load_cameras(include_secrets=True)
                enabled = {str(c["id"]): c for c in cams if c.get("enabled")}
                with self._captures_lock:
                    for cid in list(self._captures):
                        if cid not in enabled:
                            recorder.close(cid)
                            self._release_entry(self._captures.pop(cid))
                            self._online.discard(cid)
                            self._status.pop(cid, None)
                # Se gravador RTSP estiver ativo, evita abrir 2ª conexão RTSP (iCSee 1-sessão).
                recorder_status = {}
                try:
                    from core.residential_recorder import get_recorder_manager
                    recorder_status = get_recorder_manager().status()
                except Exception:
                    recorder_status = {}

                for cid, cam in enabled.items():
                    if self._stop.is_set() or self._pause.is_set():
                        break
                    now = time.monotonic()
                    url = camera_url(cam)
                    entry = self._captures.get(cid)
                    if entry is None or entry["url"] != url:
                        if entry is not None:
                            self._release_entry(entry)
                        entry = {"cap": None, "url": url, "next_try": 0.0,
                                 "failures": 0}
                        self._captures[cid] = entry
                    rec = recorder_status.get(cid) or {}
                    hub = get_latest_frame(cid, max_age_s=2.5)
                    if hub is not None and hub.get("bgr") is not None:
                        # fonte única parcial: reaproveita frame do live (sem 2ª conexão)
                        if entry.get("cap") is not None:
                            self._release_entry(entry)
                        ok, frame = True, hub.get("bgr")
                    elif rec.get("running"):
                        # gravador já está lendo o RTSP; não abrir captura paralela.
                        # Tenta usar snapshot gerado pelo ffmpeg para detecção (sem 2ª conexão).
                        if entry.get("cap") is not None:
                            self._release_entry(entry)
                        frame = None
                        ok = False
                        try:
                            safe = re.sub(r'[^a-zA-Z0-9_-]', '_', str(cid))[:24]
                            latest = RECORDINGS_DIR / f"{safe}_latest.jpg"
                            if latest.exists() and (time.time() - latest.stat().st_mtime) < 10:
                                import cv2 as _cv2
                                data = latest.read_bytes()
                                if data:
                                    import numpy as _np
                                    arr = _np.frombuffer(data, dtype=_np.uint8)
                                    frame = _cv2.imdecode(arr, _cv2.IMREAD_REDUCED_COLOR_2)
                                    if frame is not None and frame.shape[1] > 640:
                                        frame = _cv2.resize(frame, (480, int(frame.shape[0] * 480 / frame.shape[1])),
                                                            interpolation=_cv2.INTER_AREA)
                                    ok = frame is not None
                        except Exception:
                            ok, frame = False, None
                        self._status[cid] = {
                            "name": cam.get("name", ""), "state": "recording",
                            "retry_in": 0.0,
                        }
                        self._online.add(cid)
                        if not ok or frame is None:
                            continue
                    else:
                        if now < entry["next_try"]:
                            self._status[cid] = {
                                "name": cam.get("name", ""), "state": "offline",
                                "retry_in": round(entry["next_try"] - now, 1),
                            }
                            continue
                        ok, frame = False, None
                        try:
                            if entry["cap"] is None or not entry["cap"].isOpened():
                                entry["cap"] = _open_capture(
                                    url, 4000, 4000, cam.get("allowed_subnets"))
                            if entry["cap"] is not None and entry["cap"].isOpened():
                                ok, frame = entry["cap"].read()
                        except Exception:
                            ok, frame = False, None
                    if not ok or frame is None:
                        recorder.close(cid)
                        self._release_entry(entry)
                        entry["failures"] += 1
                        backoff = min(300.0,
                                      5.0 * (2 ** min(entry["failures"] - 1, 6)))
                        entry["next_try"] = now + backoff
                        self._status[cid] = {
                            "name": cam.get("name", ""), "state": "offline",
                            "retry_in": round(backoff, 1),
                        }
                        if cid in self._online:
                            self._online.discard(cid)
                            self._emit({"camera_id": cid,
                                        "camera_name": cam.get("name", ""),
                                        "kind": "connection_lost", "detail": ""})
                        continue
                    entry["failures"] = 0
                    self._status[cid] = {
                        "name": cam.get("name", ""), "state": "online",
                        "retry_in": 0.0,
                    }
                    if cid not in self._online:
                        self._online.add(cid)
                        self._emit({"camera_id": cid,
                                    "camera_name": cam.get("name", ""),
                                    "kind": "connection_restored", "detail": ""})
                    # gravação contínua segmentada (reusa frame do monitor, sem RTSP extra)
                    try:
                        rec_fps = max(1.0, min(10.0, 1.0 / max(0.3, float(self.interval))))
                        recorder.write(cam, frame, fps=rec_fps)
                    except Exception:
                        pass
                    # buffer para clipe de evento sem abrir RTSP extra
                    try:
                        buf = frame_buffers.setdefault(cid, deque(maxlen=12))
                        buf.append(frame.copy())
                    except Exception:
                        pass
                    for event in self.detector.analyze(cam, frame):
                        # Snapshot rápido (best-effort) para evento.
                        try:
                            import cv2 as _cv2
                            SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
                            safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(cam.get("id") or "cam"))[:24]
                            unique = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
                            snap = str(SNAPSHOT_DIR / f"{safe}_{unique}.jpg")
                            ok_jpg, buf = _cv2.imencode('.jpg', frame, [int(_cv2.IMWRITE_JPEG_QUALITY), 82])
                            if ok_jpg:
                                Path(snap).write_bytes(buf.tobytes())
                                _restrict_permissions(Path(snap))
                                event["snapshot"] = snap
                        except Exception:
                            pass
                        saved = self._emit(event)
                        if event.get("kind") in ("motion", "person"):
                            ev_id = str((saved or event).get("id") or "")
                            frames = list(frame_buffers.get(cid, []))
                            def _clip_job(eid=ev_id, cam_id=str(cid), clip_frames=frames):
                                path = record_clip_from_frames(clip_frames, cam_id=cam_id, fps=2.0)
                                if path and eid:
                                    update_event(eid, {"clip_path": path})
                            threading.Thread(target=_clip_job, daemon=True,
                                             name="jarvis-cam-clip").start()
                if self._pause.is_set():
                    self._pause.wait(self.interval)
                else:
                    self._stop.wait(self.interval)
        finally:
            with self._captures_lock:
                for entry in self._captures.values():
                    self._release_entry(entry)
                self._captures.clear()
            self._online.clear()
