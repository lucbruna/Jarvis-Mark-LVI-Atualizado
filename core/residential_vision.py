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
import ipaddress
import json
import math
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

KINDS = ("ip", "rtsp", "onvif")
EVENT_KINDS = ("motion", "person", "connection_lost", "connection_restored",
               "persistence_error")
MAX_EVENTS = 200
_DEFAULT_COOLDOWN = 30.0
_ONVIF_MULTICAST = "239.255.255.250"
_ONVIF_PORT = 3702
_IO_LOCK = threading.RLock()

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


def newly_enabled_camera_ids(cameras: list[dict],
                               camera_id: Optional[str] = None) -> list[str]:
    """IDs que esta tentativa pode ativar, excluindo câmeras já habilitadas."""
    return [
        str(cam["id"]) for cam in cameras
        if cam.get("id") is not None
        and not cam.get("enabled")
        and (camera_id is None or str(cam["id"]) == str(camera_id))
    ]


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
        scheme = "http" if str(cam.get("kind")) == "ip" else "rtsp"
        port = int(cam.get("port") or 554)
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


def _bounded_timeout(value, default: float = 3.0,
                     minimum: float = 0.25, maximum: float = 60.0) -> float:
    """Normaliza timeouts externos e impede espera infinita ou excessiva."""
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        seconds = float(default)
    if not math.isfinite(seconds):
        seconds = float(default)
    return max(float(minimum), min(float(maximum), seconds))


def discover_onvif(timeout: float = 2.0,
                   allowed_subnets: Iterable = ()) -> list[dict]:
    """Descobre câmeras ONVIF na LAN por WS-Discovery multicast (opt-in)."""
    nets = _parse_cidrs(allowed_subnets)
    discovery_timeout = _bounded_timeout(timeout, default=2.0, minimum=0.2, maximum=5.0)
    packet = _PROBE_XML.format(uid=uuid.uuid4()).encode("utf-8")
    results: list[dict] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(discovery_timeout)
        sock.sendto(packet, (_ONVIF_MULTICAST, _ONVIF_PORT))
        deadline = time.monotonic() + discovery_timeout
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



# ── ONVIF Media: resolução autenticada do stream RTSP ────────────────────────

_ONVIF_NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tt": "http://www.onvif.org/ver10/schema",
    "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
    "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
}
for _prefix, _uri in _ONVIF_NS.items():
    ET.register_namespace(_prefix, _uri)


def _onvif_local_text(root, name: str) -> str:
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] == name and node.text:
            return node.text.strip()
    return ""


def _onvif_soap(endpoint: str, action: str, body_xml: str,
                username: str = "", password: str = "",
                timeout: float = 4.0) -> ET.Element:
    """Executa SOAP ONVIF com WS-Security UsernameToken PasswordDigest."""
    import hashlib
    import requests
    from requests.auth import HTTPDigestAuth

    seconds = _bounded_timeout(timeout, default=4.0, minimum=0.5, maximum=15.0)
    envelope = ET.Element(f"{{{_ONVIF_NS['s']}}}Envelope")
    header = ET.SubElement(envelope, f"{{{_ONVIF_NS['s']}}}Header")
    if username:
        security = ET.SubElement(header, f"{{{_ONVIF_NS['wsse']}}}Security")
        security.set(f"{{{_ONVIF_NS['s']}}}mustUnderstand", "1")
        token = ET.SubElement(security, f"{{{_ONVIF_NS['wsse']}}}UsernameToken")
        ET.SubElement(token, f"{{{_ONVIF_NS['wsse']}}}Username").text = username
        nonce = os.urandom(20)
        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        digest = base64.b64encode(
            hashlib.sha1(nonce + created.encode("utf-8") + password.encode("utf-8")).digest()
        ).decode("ascii")
        pwd = ET.SubElement(token, f"{{{_ONVIF_NS['wsse']}}}Password")
        pwd.set("Type", "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest")
        pwd.text = digest
        ET.SubElement(token, f"{{{_ONVIF_NS['wsse']}}}Nonce").text = base64.b64encode(nonce).decode("ascii")
        ET.SubElement(token, f"{{{_ONVIF_NS['wsu']}}}Created").text = created
    body = ET.SubElement(envelope, f"{{{_ONVIF_NS['s']}}}Body")
    body.append(ET.fromstring(body_xml))
    payload = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    headers = {
        "Content-Type": 'application/soap+xml; charset=utf-8; action="' + action + '"',
        "SOAPAction": action,
    }
    auth = HTTPDigestAuth(username, password) if username else None
    response = requests.post(endpoint, data=payload, headers=headers, auth=auth,
                             timeout=(seconds, seconds))
    response.raise_for_status()
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as exc:
        raise RuntimeError("A câmera retornou uma resposta ONVIF inválida.") from exc
    if any(node.tag.rsplit("}", 1)[-1] == "Fault" for node in root.iter()):
        fault = _onvif_local_text(root, "Text") or "operação recusada"
        raise RuntimeError("Falha SOAP ONVIF: " + fault)
    return root


def get_onvif_stream_uri(host: str, username: str = "", password: str = "",
                         device_service_url: str = "", timeout: float = 4.0,
                         allowed_subnets: Iterable = ()) -> dict:
    """Obtém o RTSP via Device.GetCapabilities e Media.GetStreamUri.

    Devolve URI sem credenciais; estas permanecem separadas para armazenamento
    cifrado pelo cadastro normal de câmeras.
    """
    import requests
    try:
        pinned = validate_target(host, allowed_subnets)
        endpoint = str(device_service_url or f"http://{pinned}/onvif/device_service").strip()
        parts = urlsplit(endpoint)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SecurityError("Endpoint ONVIF inválido.")
        if validate_target(endpoint, allowed_subnets) != pinned:
            raise SecurityError("Endpoint ONVIF aponta para outro dispositivo.")
        caps_xml = (
            '<tds:GetCapabilities xmlns:tds="' + _ONVIF_NS["tds"] + '">'
            '<tds:Category>All</tds:Category></tds:GetCapabilities>'
        )
        root = _onvif_soap(
            endpoint, "http://www.onvif.org/ver10/device/wsdl/GetCapabilities",
            caps_xml, username, password, timeout,
        )
        media_xaddr = ""
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] == "Media":
                media_xaddr = _onvif_local_text(node, "XAddr")
                if media_xaddr:
                    break
        if not media_xaddr:
            raise RuntimeError("A câmera não anunciou o serviço ONVIF Media.")
        media_parts = urlsplit(media_xaddr)
        if media_parts.scheme not in ("http", "https") or not media_parts.hostname:
            raise SecurityError("Endpoint ONVIF Media inválido.")
        if validate_target(media_xaddr, allowed_subnets) != pinned:
            raise SecurityError("Endpoint Media aponta para outro dispositivo.")
        profiles_xml = '<trt:GetProfiles xmlns:trt="' + _ONVIF_NS["trt"] + '"/>'
        profiles = _onvif_soap(
            media_xaddr, "http://www.onvif.org/ver10/media/wsdl/GetProfiles",
            profiles_xml, username, password, timeout,
        )
        profile = next((n for n in profiles.iter()
                        if n.tag.rsplit("}", 1)[-1] == "Profiles"), None)
        token = str(profile.attrib.get("token") or "") if profile is not None else ""
        if not token:
            raise RuntimeError("A câmera não retornou perfil de vídeo ONVIF.")
        stream_xml = (
            '<trt:GetStreamUri xmlns:trt="' + _ONVIF_NS["trt"] + '">'
            '<trt:StreamSetup><tt:Stream xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream>'
            '<tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema"><tt:Protocol>RTSP</tt:Protocol></tt:Transport>'
            '</trt:StreamSetup><trt:ProfileToken>' +
            __import__("xml.sax.saxutils", fromlist=["escape"]).escape(token) +
            '</trt:ProfileToken></trt:GetStreamUri>'
        )
        stream = _onvif_soap(
            media_xaddr, "http://www.onvif.org/ver10/media/wsdl/GetStreamUri",
            stream_xml, username, password, timeout,
        )
        raw_uri = _onvif_local_text(stream, "Uri")
        if not raw_uri:
            raise RuntimeError("A câmera não retornou URI RTSP.")
        uri_parts = urlsplit(raw_uri)
        if uri_parts.scheme.lower() not in ("rtsp", "rtsps") or not uri_parts.hostname:
            raise SecurityError("A câmera retornou um URI de vídeo não permitido.")
        if validate_target(raw_uri, allowed_subnets) != pinned:
            raise SecurityError("O fluxo RTSP aponta para outro dispositivo.")
        clean_netloc = uri_parts.netloc.rsplit("@", 1)[-1]
        clean = urlunsplit((uri_parts.scheme, clean_netloc, uri_parts.path or "/",
                            uri_parts.query, ""))
        return {"ok": True, "url": clean, "profile_token": token, "error": ""}
    except requests.RequestException:
        return {"ok": False, "error": "Falha de comunicação/autenticação com ONVIF."}
    except Exception as exc:
        return {"ok": False, "error": redact(str(exc), [password, username])}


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
    timeout_ms = int(_bounded_timeout(float(open_timeout_ms) / 1000.0, default=5.0) * 1000)
    read_ms = int(_bounded_timeout(float(read_timeout_ms) / 1000.0, default=5.0) * 1000)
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
    if is_network:
        # Never silently fall back to an unbounded RTSP/HTTP open: some OpenCV
        # builds lack FFmpeg timeout properties or reject the params overload.
        # A clear failure is safer than freezing a worker indefinitely.
        if not params:
            raise RuntimeError(
                "OpenCV/FFmpeg não oferece propriedades de timeout para fluxo de rede."
            )
        try:
            return cv2.VideoCapture(url, backend, params)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "Backend FFmpeg não aceitou timeouts de abertura/leitura."
            ) from exc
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
    timeout_s = _bounded_timeout(timeout, default=3.0, minimum=0.25, maximum=60.0)
    limit_ms = int(timeout_s * 1000)
    started = time.monotonic()
    cap = None
    try:
        cap = _open_capture(url, limit_ms, limit_ms, cam.get("allowed_subnets"))
        if not cap.isOpened():
            return {"ok": False, "error": "Não foi possível abrir o fluxo da câmera."}
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = cap.read()
        if not ok or frame is None:
            return {"ok": False, "error": "Câmera aberta, mas sem imagem (verifique RTSP/usuário)."}
        if (time.monotonic() - started) > timeout_s + 0.5:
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
        self._thread: Optional[threading.Thread] = None
        self._online: set[str] = set()
        self._listeners: list[Callable[[dict], None]] = []
        self._captures: dict[str, dict] = {}
        self._status: dict[str, dict] = {}
        # Small, in-memory preview frames copied from the existing monitor
        # capture. ULTRA reads this cache; it never opens another RTSP stream.
        self._latest_frames: dict[str, object] = {}
        # Serializa start/stop inclusive durante o join: sem isso, um start
        # imediato após stop poderia limpar o Event enquanto a thread antiga
        # ainda está viva e criar dois loops de captura simultâneos.
        self._lifecycle_lock = threading.Lock()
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

    def latest_frame(self, camera_id: str):
        """Return a detached preview frame from the existing monitor capture."""
        with self._captures_lock:
            frame = self._latest_frames.get(str(camera_id))
            return frame.copy() if frame is not None else None

    def start(self) -> bool:
        # start/stop são transações: nunca rearmar o Event enquanto uma thread
        # anterior ainda executa _loop. O retorno informa se a vigilância está
        # efetivamente ativa, para que a interface não anuncie falso sucesso.
        with self._lifecycle_lock:
            with self._ctrl_lock:
                th = self._thread
                if th and th.is_alive() and not self._stop.is_set():
                    return True
                if th and th.is_alive():
                    self._stop.set()
            if th and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=8.0)
            # Se o backend ainda estiver bloqueado, falha fechado: não cria um
            # segundo loop concorrente. Uma nova tentativa poderá iniciar depois.
            if th and th.is_alive():
                return False
            with self._ctrl_lock:
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._loop, name="JarvisResidentialVision",
                    daemon=True)
                self._thread.start()
                return self._thread.is_alive()

    def stop(self) -> None:
        with self._lifecycle_lock:
            with self._ctrl_lock:
                self._stop.set()
                th = self._thread
            # Aguarda o loop liberar as capturas na própria thread (evita release
            # concorrente de decodificador FFmpeg). O timeout cobre o read timeout.
            if (th and th.is_alive()
                    and th is not threading.current_thread()):
                th.join(timeout=8.0)
            if th is None or not th.is_alive():
                with self._captures_lock:
                    for entry in self._captures.values():
                        self._release_entry(entry)
                    self._captures.clear()
                    self._status.clear()
                    self._latest_frames.clear()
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

    def _emit(self, event: dict) -> None:
        err = ""
        try:
            record_event(event)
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

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                with _IO_LOCK:
                    cams = load_cameras(include_secrets=True)
                enabled = {str(c["id"]): c for c in cams if c.get("enabled")}
                with self._captures_lock:
                    for cid in list(self._captures):
                        if cid not in enabled:
                            self._release_entry(self._captures.pop(cid))
                            self._online.discard(cid)
                            self._status.pop(cid, None)
                            self._latest_frames.pop(cid, None)
                for cid, cam in enabled.items():
                    if self._stop.is_set():
                        break
                    now = time.monotonic()
                    url = camera_url(cam)
                    with self._captures_lock:
                        entry = self._captures.get(cid)
                        if entry is None or entry["url"] != url:
                            if entry is not None:
                                self._release_entry(entry)
                            entry = {"cap": None, "url": url, "next_try": 0.0,
                                     "failures": 0}
                            self._captures[cid] = entry
                    if now < entry["next_try"]:
                        with self._captures_lock:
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
                        self._release_entry(entry)
                        with self._captures_lock:
                            self._latest_frames.pop(cid, None)
                        entry["failures"] += 1
                        backoff = min(300.0,
                                      5.0 * (2 ** min(entry["failures"] - 1, 6)))
                        entry["next_try"] = now + backoff
                        with self._captures_lock:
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
                    try:
                        import cv2
                        preview = frame
                        height, width = frame.shape[:2]
                        if width > 480 or height > 360:
                            scale = min(480.0 / width, 360.0 / height)
                            preview = cv2.resize(
                                frame, (max(1, int(width * scale)), max(1, int(height * scale))),
                                interpolation=cv2.INTER_AREA,
                            )
                        preview = preview.copy()
                    except Exception:
                        preview = None
                    with self._captures_lock:
                        self._status[cid] = {
                            "name": cam.get("name", ""), "state": "online",
                            "retry_in": 0.0,
                        }
                        if preview is not None:
                            self._latest_frames[cid] = preview
                    if cid not in self._online:
                        self._online.add(cid)
                        self._emit({"camera_id": cid,
                                    "camera_name": cam.get("name", ""),
                                    "kind": "connection_restored", "detail": ""})
                    for event in self.detector.analyze(cam, frame):
                        self._emit(event)
                self._stop.wait(self.interval)
        finally:
            with self._captures_lock:
                for entry in self._captures.values():
                    self._release_entry(entry)
                self._captures.clear()
                self._latest_frames.clear()
            self._online.clear()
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
        self._thread: Optional[threading.Thread] = None
        self._online: set[str] = set()
        self._listeners: list[Callable[[dict], None]] = []
        self._captures: dict[str, dict] = {}
        self._status: dict[str, dict] = {}
        # Small, in-memory preview frames copied from the existing monitor
        # capture. ULTRA reads this cache; it never opens another RTSP stream.
        self._latest_frames: dict[str, object] = {}
        # Serializa start/stop inclusive durante o join: sem isso, um start
        # imediato após stop poderia limpar o Event enquanto a thread antiga
        # ainda está viva e criar dois loops de captura simultâneos.
        self._lifecycle_lock = threading.Lock()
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

    def latest_frame(self, camera_id: str):
        """Return a detached preview frame from the existing monitor capture."""
        with self._captures_lock:
            frame = self._latest_frames.get(str(camera_id))
            return frame.copy() if frame is not None else None

    def start(self) -> bool:
        # start/stop são transações: nunca rearmar o Event enquanto uma thread
        # anterior ainda executa _loop. O retorno informa se a vigilância está
        # efetivamente ativa, para que a interface não anuncie falso sucesso.
        with self._lifecycle_lock:
            with self._ctrl_lock:
                th = self._thread
                if th and th.is_alive() and not self._stop.is_set():
                    return True
                if th and th.is_alive():
                    self._stop.set()
            if th and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=8.0)
            # Se o backend ainda estiver bloqueado, falha fechado: não cria um
            # segundo loop concorrente. Uma nova tentativa poderá iniciar depois.
            if th and th.is_alive():
                return False
            with self._ctrl_lock:
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._loop, name="JarvisResidentialVision",
                    daemon=True)
                self._thread.start()
                return self._thread.is_alive()

    def stop(self) -> None:
        with self._lifecycle_lock:
            with self._ctrl_lock:
                self._stop.set()
                th = self._thread
            # Aguarda o loop liberar as capturas na própria thread (evita release
            # concorrente de decodificador FFmpeg). O timeout cobre o read timeout.
            if (th and th.is_alive()
                    and th is not threading.current_thread()):
                th.join(timeout=8.0)
            if th is None or not th.is_alive():
                with self._captures_lock:
                    for entry in self._captures.values():
                        self._release_entry(entry)
                    self._captures.clear()
                    self._status.clear()
                    self._latest_frames.clear()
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

    def _emit(self, event: dict) -> None:
        err = ""
        try:
            record_event(event)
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

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                with _IO_LOCK:
                    cams = load_cameras(include_secrets=True)
                enabled = {str(c["id"]): c for c in cams if c.get("enabled")}
                with self._captures_lock:
                    for cid in list(self._captures):
                        if cid not in enabled:
                            self._release_entry(self._captures.pop(cid))
                            self._online.discard(cid)
                            self._status.pop(cid, None)
                            self._latest_frames.pop(cid, None)
                for cid, cam in enabled.items():
                    if self._stop.is_set():
                        break
                    now = time.monotonic()
                    url = camera_url(cam)
                    with self._captures_lock:
                        entry = self._captures.get(cid)
                        if entry is None or entry["url"] != url:
                            if entry is not None:
                                self._release_entry(entry)
                            entry = {"cap": None, "url": url, "next_try": 0.0,
                                     "failures": 0}
                            self._captures[cid] = entry
                    if now < entry["next_try"]:
                        with self._captures_lock:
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
                        self._release_entry(entry)
                        with self._captures_lock:
                            self._latest_frames.pop(cid, None)
                        entry["failures"] += 1
                        backoff = min(300.0,
                                      5.0 * (2 ** min(entry["failures"] - 1, 6)))
                        entry["next_try"] = now + backoff
                        with self._captures_lock:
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
                    try:
                        import cv2
                        preview = frame
                        height, width = frame.shape[:2]
                        if width > 480 or height > 360:
                            scale = min(480.0 / width, 360.0 / height)
                            preview = cv2.resize(
                                frame, (max(1, int(width * scale)), max(1, int(height * scale))),
                                interpolation=cv2.INTER_AREA,
                            )
                        preview = preview.copy()
                    except Exception:
                        preview = None
                    with self._captures_lock:
                        self._status[cid] = {
                            "name": cam.get("name", ""), "state": "online",
                            "retry_in": 0.0,
                        }
                        if preview is not None:
                            self._latest_frames[cid] = preview
                    if cid not in self._online:
                        self._online.add(cid)
                        self._emit({"camera_id": cid,
                                    "camera_name": cam.get("name", ""),
                                    "kind": "connection_restored", "detail": ""})
                    for event in self.detector.analyze(cam, frame):
                        self._emit(event)
                self._stop.wait(self.interval)
        finally:
            with self._captures_lock:
                for entry in self._captures.values():
                    self._release_entry(entry)
                self._captures.clear()
                self._latest_frames.clear()
            self._online.clear()
