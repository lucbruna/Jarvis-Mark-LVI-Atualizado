from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

try:
    import ssl as _ssl
except Exception:  # pragma: no cover - Android builds may vary
    _ssl = None



class DesktopLinkError(RuntimeError):
    """Safe error raised by the optional Android-to-desktop link."""


class AndroidAesGcm:
    """AES-256-GCM via Android's platform Cipher; no bundled native crypto.

    Key derivation deliberately stays in pure Python (hashlib.pbkdf2_hmac,
    always present in the embedded CPython). The previous version derived
    through JCE PBKDF2WithHmacSHA256 + PBEKeySpec + jarray("b")([...]) —
    three pyjnius conversion points, any of which failing made encrypt()
    raise before a single byte reached the PC ("Não foi possível
    inicializar a criptografia Android"), even though pairing worked.
    Only the AES-GCM primitive itself still goes through Java.
    """

    SALT = b"JARVIS-DASHBOARD-v1"
    ROUNDS = 200_000

    @staticmethod
    def _derive_key(pairing_key: str) -> bytes:
        """Identical to dashboard.server._derive_key on the PC."""
        return hashlib.pbkdf2_hmac(
            "sha256", str(pairing_key).encode("utf-8"),
            AndroidAesGcm.SALT, AndroidAesGcm.ROUNDS, dklen=32,
        )

    @staticmethod
    def _java_bytes(jarray, data: bytes):
        """Python bytes -> Java byte[] (signed), element by element."""
        arr = jarray("b", len(data))
        for i, value in enumerate(data):
            arr[i] = value - 256 if value >= 128 else value
        return arr

    @staticmethod
    def _to_bytes(java_bytes) -> bytes:
        if isinstance(java_bytes, (bytes, bytearray)):
            return bytes(java_bytes)
        return bytes((int(value) + 256) % 256 for value in java_bytes)

    def encrypt(self, pairing_key: str, message: str) -> str:
        try:
            from jnius import autoclass, jarray
            SecretKeySpec = autoclass("javax.crypto.spec.SecretKeySpec")
            Cipher = autoclass("javax.crypto.Cipher")
            GCMParameterSpec = autoclass("javax.crypto.spec.GCMParameterSpec")

            key = SecretKeySpec(self._java_bytes(jarray, self._derive_key(pairing_key)), "AES")
            nonce = os.urandom(12)
            cipher = Cipher.getInstance("AES/GCM/NoPadding")
            # Cipher.ENCRYPT_MODE == 1 (avoid another autoclass field lookup).
            cipher.init(1, key, GCMParameterSpec(128, self._java_bytes(jarray, nonce)))
            encrypted = self._to_bytes(
                cipher.doFinal(self._java_bytes(jarray, message.encode("utf-8")))
            )
            return base64.b64encode(nonce + encrypted).decode("ascii")
        except DesktopLinkError:
            raise
        except Exception as exc:
            raise DesktopLinkError(
                "Não foi possível inicializar a criptografia Android para o PC"
                f" ({type(exc).__name__})."
            ) from None


class DesktopLink:
    """Explicit, on-demand client for the existing JARVIS desktop dashboard."""

    MAX_COMMAND_CHARS = 2000

    @staticmethod
    def normalize_base_url(base_url: str) -> str:
        base = (base_url or "").strip().rstrip("/")
        if base and "://" not in base:
            # Bare "IP:port" (the format the PC shows for manual entry):
            # the dashboard HTTPS port is 8001; anything else defaults to the
            # plain-HTTP LAN port, the desktop's out-of-the-box mode.
            bare_port = base.rsplit(":", 1)[-1] if ":" in base else ""
            base = ("https://" if bare_port == "8001" else "http://") + base
        parsed = urlparse(base)
        if (parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise DesktopLinkError(
                "Informe a URL do PC (https://IP:8001 ou http://IP:8000)."
            )
        if parsed.path not in ("", "/"):
            raise DesktopLinkError("Informe somente o endereco base do Jarvis no PC.")
        return base

    def __init__(self, base_url: str, *, opener=None, crypto=None, timeout: float = 8.0):
        self.base_url = self.normalize_base_url(base_url)
        self.opener = opener or urlopen
        self.crypto = crypto or AndroidAesGcm()
        self.timeout = max(3.0, min(float(timeout), 15.0))
        self.token = ""
        self.pairing_key = ""

    @classmethod
    def probe(cls, base_url: str, *, opener=None, timeout: float = 3.0) -> dict:
        """Probe a candidate PC endpoint. Used for LAN discovery/reconnect."""
        link = cls.__new__(cls)
        link.base_url = cls.normalize_base_url(base_url)
        link.opener = opener or urlopen
        link.crypto = None
        link.timeout = max(1.0, min(float(timeout), 10.0))
        link.token = ""
        link.pairing_key = ""
        data = link._request("/api/discovery", None, token="", method="GET")
        if data.get("ok") is not True or data.get("service") != "jarvis-mark-lvi":
            raise DesktopLinkError("Endpoint Jarvis no PC nao reconhecido.")
        data["base_url"] = link.base_url
        return data

    @classmethod
    def discover(cls, candidates, *, opener=None, timeout: float = 2.5) -> dict:
        """Return the first reachable Jarvis desktop from candidate base URLs."""
        last_error = None
        for candidate in candidates or []:
            try:
                return cls.probe(candidate, opener=opener, timeout=timeout)
            except Exception as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise DesktopLinkError("Nenhum Jarvis no PC foi encontrado na rede local.")

    def _request(self, path: str, payload: dict | None, token: str = "", method: str = "POST") -> dict:
        body = (json.dumps(payload, separators=(",", ":")).encode("utf-8")
                if payload is not None else None)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            kwargs = {"timeout": self.timeout}
            if self.base_url.lower().startswith("https://") and _ssl is not None:
                # Dashboard uses self-signed cert by default; accept it for local pairing.
                ctx = _ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = _ssl.CERT_NONE
                kwargs["context"] = ctx
            try:
                with self.opener(request, **kwargs) as response:
                    raw = response.read(65537)
            except TypeError:
                # Test doubles/simple openers may not accept ssl context.
                kwargs.pop("context", None)
                with self.opener(request, **kwargs) as response:
                    raw = response.read(65537)
            if len(raw) > 65536:
                raise DesktopLinkError("Resposta do PC excedeu o limite permitido.")
            result = json.loads(raw.decode("utf-8"))
        except HTTPError as exc:
            if exc.code in (307, 308):
                loc = exc.headers.get("Location") if exc.headers else None
                if loc:
                    request = Request(loc, data=body, headers=headers, method=method)
                    try:
                        with self.opener(request, **kwargs) as response:
                            raw = response.read(65537)
                        if len(raw) > 65536:
                            raise DesktopLinkError("Resposta do PC excedeu o limite permitido.")
                        result = json.loads(raw.decode("utf-8"))
                        if not isinstance(result, dict):
                            raise DesktopLinkError("Formato de resposta inesperado do PC.")
                        return result
                    except Exception:
                        pass
            if exc.code in (401, 403):
                raise DesktopLinkError("Pareamento recusado ou sessao expirada.") from None
            if exc.code == 429:
                raise DesktopLinkError("Muitas tentativas. Aguarde antes de parear novamente.") from None
            raise DesktopLinkError(f"O PC respondeu com erro HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise DesktopLinkError("PC indisponivel. Verifique URL/rede, se o dashboard esta aberto e se o PC e o celular estao na mesma rede.") from None
        except (ValueError, UnicodeDecodeError):
            raise DesktopLinkError("O PC retornou uma resposta invalida.") from None
        if not isinstance(result, dict):
            raise DesktopLinkError("Formato de resposta inesperado do PC.")
        return result

    def pair(self, pairing_key: str) -> None:
        pin = re.sub(r"\s+", "", str(pairing_key or "")).upper()
        if not re.fullmatch(r"[A-HJ-KM-NP-Z2-9]{8}", pin):
            raise DesktopLinkError("Digite o código de pareamento de 8 caracteres mostrado no PC.")
        result = self._request("/login", {"pin": pin})
        token = result.get("token")
        if result.get("ok") is not True or not isinstance(token, str) or not token:
            raise DesktopLinkError("O PC não confirmou o pareamento.")
        self.token = token
        self.pairing_key = pin

    def send_command(self, command: str) -> str:
        text = " ".join(str(command or "").split())
        if not self.token or not self.pairing_key:
            raise DesktopLinkError("Conecte o Jarvis ao PC antes de enviar comandos.")
        if not text:
            raise DesktopLinkError("Digite um comando para o PC.")
        if len(text) > self.MAX_COMMAND_CHARS:
            raise DesktopLinkError("O comando é muito longo.")
        encrypted = self.crypto.encrypt(self.pairing_key, text)
        result = self._request("/api/command", {"enc": encrypted}, self.token)
        command_id = result.get("command_id")
        if (result.get("ok") is not True or not isinstance(command_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", command_id)):
            raise DesktopLinkError("O PC não confirmou o recebimento do comando.")
        return command_id

    def get_command_status(self, command_id: str) -> dict:
        if not self.token:
            raise DesktopLinkError("Conecte o Jarvis ao PC antes de consultar tarefas.")
        if not re.fullmatch(r"[0-9a-f]{32}", str(command_id or "")):
            raise DesktopLinkError("Identificador de comando inválido.")
        return self._request(
            "/api/command/" + command_id, None, self.token, method="GET"
        )

    def wait_for_command(self, command_id: str, timeout: float = 12.0) -> dict:
        deadline = time.monotonic() + max(0.0, min(float(timeout), 150.0))
        latest = {"command_id": command_id, "status": "queued"}
        while True:
            latest = self.get_command_status(command_id)
            if latest.get("status") in ("completed", "failed", "timeout"):
                return latest
            if time.monotonic() >= deadline:
                return latest
            time.sleep(min(0.6, max(0.0, deadline - time.monotonic())))

    def close(self) -> None:
        self.token = ""
        self.pairing_key = ""
