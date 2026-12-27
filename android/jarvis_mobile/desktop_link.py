from __future__ import annotations

import base64
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class DesktopLinkError(RuntimeError):
    """Safe error raised by the optional Android-to-desktop link."""


class AndroidAesGcm:
    """Use Android's platform crypto provider; no bundled native crypto library."""

    SALT = b"JARVIS-DASHBOARD-v1"
    ROUNDS = 200_000

    def encrypt(self, pairing_key: str, message: str) -> str:
        try:
            from jnius import autoclass, jarray
            SecretKeyFactory = autoclass("javax.crypto.SecretKeyFactory")
            PBEKeySpec = autoclass("javax.crypto.spec.PBEKeySpec")
            SecretKeySpec = autoclass("javax.crypto.spec.SecretKeySpec")
            Cipher = autoclass("javax.crypto.Cipher")
            GCMParameterSpec = autoclass("javax.crypto.spec.GCMParameterSpec")
            SecureRandom = autoclass("java.security.SecureRandom")
            JString = autoclass("java.lang.String")

            chars = JString(pairing_key).toCharArray()
            salt = jarray("b")([value if value < 128 else value - 256 for value in self.SALT])
            spec = PBEKeySpec(chars, salt, self.ROUNDS, 256)
            factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
            key_bytes = factory.generateSecret(spec).getEncoded()
            key = SecretKeySpec(key_bytes, "AES")
            nonce = jarray("b")([0] * 12)
            SecureRandom().nextBytes(nonce)
            cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key, GCMParameterSpec(128, nonce))
            nonce_bytes = bytes((value + 256) % 256 for value in nonce)
            encrypted = bytes(
                (value + 256) % 256
                for value in cipher.doFinal(message.encode("utf-8"))
            )
            return base64.b64encode(nonce_bytes + encrypted).decode("ascii")
        except Exception:
            raise DesktopLinkError(
                "Não foi possível inicializar a criptografia Android para o PC."
            ) from None


class DesktopLink:
    """Explicit, on-demand client for the existing JARVIS desktop dashboard."""

    MAX_COMMAND_CHARS = 2000

    def __init__(self, base_url: str, *, opener=None, crypto=None, timeout: float = 8.0):
        self.base_url = (base_url or "").strip().rstrip("/")
        parsed = urlparse(self.base_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise DesktopLinkError(
                "A conexão com o PC exige HTTPS válido; HTTP não é aceito."
            )
        if parsed.path not in ("", "/"):
            raise DesktopLinkError("Informe somente o endereço base do Jarvis no PC.")
        self.opener = opener or urlopen
        self.crypto = crypto or AndroidAesGcm()
        self.timeout = max(3.0, min(float(timeout), 15.0))
        self.token = ""
        self.pairing_key = ""

    def _request(self, path: str, payload: dict | None, token: str = "", method: str = "POST") -> dict:
        body = (json.dumps(payload, separators=(",", ":")).encode("utf-8")
                if payload is not None else None)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with self.opener(request, timeout=self.timeout) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise DesktopLinkError("Resposta do PC excedeu o limite permitido.")
            result = json.loads(raw.decode("utf-8"))
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise DesktopLinkError("Pareamento recusado ou sessão expirada.") from None
            if exc.code == 429:
                raise DesktopLinkError("Muitas tentativas. Aguarde antes de parear novamente.") from None
            if exc.code == 404:
                raise DesktopLinkError("Tarefa não encontrada ou expirada no PC.") from None
            raise DesktopLinkError(f"O PC respondeu com erro HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise DesktopLinkError("PC indisponível. O Jarvis móvel continua funcionando localmente.") from None
        except (ValueError, UnicodeDecodeError):
            raise DesktopLinkError("O PC retornou uma resposta inválida.") from None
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
