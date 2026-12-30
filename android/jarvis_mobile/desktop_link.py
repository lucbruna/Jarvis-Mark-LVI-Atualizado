from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPSHandler, Request, build_opener, urlopen

try:
    import ssl as _ssl
except Exception:  # pragma: no cover - Android builds may vary
    _ssl = None



class DesktopLinkError(RuntimeError):
    """Safe error raised by the optional Android-to-desktop link."""


class _FingerprintHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that accepts only the certificate shown on the PC."""

    def __init__(self, host, *, expected_fingerprint: str, **kwargs):
        self._expected_fingerprint = expected_fingerprint
        super().__init__(host, **kwargs)

    def connect(self):
        super().connect()
        certificate = self.sock.getpeercert(binary_form=True) if self.sock else None
        actual = hashlib.sha256(certificate or b"").hexdigest()
        if not hmac.compare_digest(actual, self._expected_fingerprint):
            if self.sock:
                self.sock.close()
                self.sock = None
            raise OSError("TLS certificate fingerprint does not match the PC")


class _FingerprintHTTPSHandler(HTTPSHandler):
    def __init__(self, expected_fingerprint: str):
        if _ssl is None:
            raise DesktopLinkError("HTTPS não está disponível neste aparelho.")
        context = _ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = _ssl.CERT_NONE
        super().__init__(context=context, check_hostname=False)
        self._expected_fingerprint = expected_fingerprint

    def https_open(self, req):
        expected = self._expected_fingerprint
        # `urllib.request.HTTPSHandler` stores only `_context`; it has no
        # `_check_hostname` attribute. Referencing it here raised AttributeError
        # on every HTTPS pairing, which the Android popup reported as the
        # opaque "Falha inesperada ao conectar ao PC" while the browser QR
        # login worked fine. Hostname checking is already disabled on the
        # context above, since the SHA-256 pin authenticates the certificate.
        return self.do_open(
            lambda host, **kwargs: _FingerprintHTTPSConnection(
                host, expected_fingerprint=expected, **kwargs
            ),
            req,
            context=self._context,
        )


class _Aes256:
    """Minimal AES-256 encrypt-only block cipher (FIPS-197), encrypt path only."""

    @staticmethod
    def _gf_mul(a, b):
        p = 0
        for _ in range(8):
            if b & 1:
                p ^= a
            high = a & 0x80
            a = (a << 1) & 0xFF
            if high:
                a ^= 0x1B
            b >>= 1
        return p

    @classmethod
    def _make_sbox(cls):
        def gf_inv(a):
            if a == 0:
                return 0
            result, base, exp = 1, a, 254
            while exp:
                if exp & 1:
                    result = cls._gf_mul(result, base)
                base = cls._gf_mul(base, base)
                exp >>= 1
            return result

        def rotl(x, n):
            return ((x << n) | (x >> (8 - n))) & 0xFF

        box = []
        for i in range(256):
            inv = gf_inv(i)
            box.append(inv ^ rotl(inv, 1) ^ rotl(inv, 2) ^ rotl(inv, 3) ^ rotl(inv, 4) ^ 0x63)
        return box

    _SBOX = None
    _RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D]

    def __init__(self, key: bytes):
        if _Aes256._SBOX is None:
            _Aes256._SBOX = self._make_sbox()
        sbox = _Aes256._SBOX
        w = [list(key[i:i + 4]) for i in range(0, 32, 4)]
        for i in range(8, 60):
            t = list(w[i - 1])
            if i % 8 == 0:
                t = [sbox[t[1]] ^ _Aes256._RCON[i // 8 - 1], sbox[t[2]], sbox[t[3]], sbox[t[0]]]
            elif i % 8 == 4:
                t = [sbox[x] for x in t]
            w.append([w[i - 8][j] ^ t[j] for j in range(4)])
        self._w = w

    def encrypt_block(self, block: bytes) -> bytes:
        sbox = _Aes256._SBOX
        s = list(block)

        def add_round_key(rnd):
            for c in range(4):
                word = self._w[rnd * 4 + c]
                for r in range(4):
                    s[r + 4 * c] ^= word[r]

        def sub_bytes():
            for i in range(16):
                s[i] = sbox[s[i]]

        def shift_rows():
            old = list(s)
            for r in range(4):
                for c in range(4):
                    s[r + 4 * c] = old[r + 4 * ((c + r) % 4)]

        def xtime(x):
            return ((x << 1) ^ (0x1B if x & 0x80 else 0)) & 0xFF

        def mix_columns():
            for c in range(4):
                i = 4 * c
                a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
                s[i] = xtime(a0) ^ (xtime(a1) ^ a1) ^ a2 ^ a3
                s[i + 1] = a0 ^ xtime(a1) ^ (xtime(a2) ^ a2) ^ a3
                s[i + 2] = a0 ^ a1 ^ xtime(a2) ^ (xtime(a3) ^ a3)
                s[i + 3] = (xtime(a0) ^ a0) ^ a1 ^ a2 ^ xtime(a3)

        add_round_key(0)
        for rnd in range(1, 14):
            sub_bytes()
            shift_rows()
            mix_columns()
            add_round_key(rnd)
        sub_bytes()
        shift_rows()
        add_round_key(14)
        return bytes(s)


def _aes_gcm_encrypt(key: bytes, nonce: bytes, plaintext: bytes) -> bytes:
    """AES-256-GCM encrypt with empty AAD; returns ciphertext||16-byte tag.

    Byte-identical to cryptography's AESGCM (validated in tests); pure
    Python so the phone's crypto path has no JNI/native failure surface.
    Commands are capped at 2000 chars, so the cost is a few milliseconds.
    """
    aes = _Aes256(key)
    h_int = int.from_bytes(aes.encrypt_block(b"\x00" * 16), "big")
    j0 = nonce + b"\x00\x00\x00\x01"

    ct = bytearray()
    counter = 2
    for off in range(0, len(plaintext), 16):
        block = plaintext[off:off + 16]
        stream = aes.encrypt_block(nonce + counter.to_bytes(4, "big"))
        ct.extend(a ^ b for a, b in zip(block, stream))
        counter += 1

    def gmul(x, y):
        z, v = 0, y
        for i in range(128):
            if (x >> (127 - i)) & 1:
                z ^= v
            v = (v >> 1) ^ 0xE1000000000000000000000000000000 if v & 1 else v >> 1
        return z

    y = 0
    padded = bytes(ct) + b"\x00" * ((-len(ct)) % 16)
    padded += (0).to_bytes(8, "big") + (len(ct) * 8).to_bytes(8, "big")
    for off in range(0, len(padded), 16):
        y = gmul(y ^ int.from_bytes(padded[off:off + 16], "big"), h_int)
    tag = (y ^ int.from_bytes(aes.encrypt_block(j0), "big")).to_bytes(16, "big")
    return bytes(ct) + tag


class AndroidAesGcm:
    """AES-256-GCM for the desktop link; deliberately no JNI/JCE at all.

    History: the original version derived the key through JCE
    PBKDF2WithHmacSHA256/PBEKeySpec and a later version fed Java byte[]
    arrays built element-by-element via pyjnius — the first made
    encrypt() raise a Python error on device, the second crashed the app
    outright (native), in both cases before a byte reached the PC. Key
    derivation (hashlib) and the cipher itself are now pure Python with
    no native surface; the wire format is unchanged (nonce||ct||tag),
    so the desktop decrypts it with its standard AESGCM.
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

    def encrypt(self, pairing_key: str, message: str) -> str:
        try:
            nonce = os.urandom(12)
            encrypted = _aes_gcm_encrypt(
                self._derive_key(pairing_key), nonce, message.encode("utf-8")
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

    def __init__(self, base_url: str, *, opener=None, crypto=None, timeout: float = 8.0,
                 tls_fingerprint: str = ""):
        self.base_url = self.normalize_base_url(base_url)
        fingerprint = re.sub(r"[^0-9a-f]", "", str(tls_fingerprint or "").casefold())
        if fingerprint and not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise DesktopLinkError("A impressão digital TLS deve conter 64 dígitos hexadecimais.")
        self.tls_fingerprint = fingerprint
        self._custom_opener = opener is not None
        if opener is not None:
            self.opener = opener
        elif fingerprint:
            # Pin the TLS certificate even when the user typed the plain-HTTP
            # manual address (IP:8000) shown on the PC: the dashboard redirects
            # POST /login to https://IP:8001/login with 307, and that redirect
            # must be verified against the same fingerprint.
            self.opener = build_opener(_FingerprintHTTPSHandler(fingerprint)).open
        else:
            self.opener = urlopen
        self.crypto = crypto or AndroidAesGcm()
        self.timeout = max(3.0, min(float(timeout), 15.0))
        self.token = ""
        self.pairing_key = ""
        self.device_token = ""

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
        link.device_token = ""
        link.tls_fingerprint = ""
        link._custom_opener = opener is not None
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
        if (self.base_url.lower().startswith("https://")
                and not self.tls_fingerprint
                and not self._custom_opener
                and not (self.crypto is None and path == "/api/discovery")):
            raise DesktopLinkError(
                "HTTPS exige a impressão digital SHA-256 mostrada no painel Remote Control do PC."
            )
        body = (json.dumps(payload, separators=(",", ":")).encode("utf-8")
                if payload is not None else None)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            kwargs = {"timeout": self.timeout}
            # The custom HTTPS opener verifies the certificate fingerprint
            # before any token or command is sent. HTTP remains available for
            # explicitly local, non-TLS connections.
            if (self.base_url.lower().startswith("https://")
                    and self.crypto is None and path == "/api/discovery"
                    and _ssl is not None):
                # Discovery returns public service metadata only. Let it read
                # a self-signed certificate so the UI can show the fingerprint;
                # authenticated endpoints still require an explicit pin.
                context = _ssl.create_default_context()
                context.check_hostname = False
                context.verify_mode = _ssl.CERT_NONE
                kwargs["context"] = context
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
            if exc.code in (307, 308):
                raise DesktopLinkError(
                    "O PC redirecionou para HTTPS. Use https://IP:8001 e informe "
                    "a impressão digital TLS mostrada no painel Remote Control."
                ) from None
            if exc.code in (401, 403):
                raise DesktopLinkError("Pareamento recusado ou sessao expirada.") from None
            if exc.code == 429:
                raise DesktopLinkError("Muitas tentativas. Aguarde antes de parear novamente.") from None
            raise DesktopLinkError(f"O PC respondeu com erro HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError) as exc:
            if "fingerprint" in str(getattr(exc, "reason", exc)).casefold():
                raise DesktopLinkError(
                    "O certificado HTTPS do PC não corresponde à impressão digital informada."
                ) from None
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
        device_token = result.get("device_token")
        self.device_token = device_token if isinstance(device_token, str) else ""

    def reconnect(self, device_token: str) -> bool:
        """Mint a fresh session from a remembered device_token (fixed sync).

        The desktop persists paired devices, so after app/PC restarts the
        phone reconnects with no new 8-char code. Raises DesktopLinkError
        when the PC does not recognize the device any more (revoked, or a
        desktop that predates persistent pairing).
        """
        device_token = (device_token or "").strip()
        if not device_token:
            return False
        result = self._request("/api/device-login", {"device_token": device_token})
        token = result.get("token")
        key = result.get("key")
        if (result.get("ok") is not True or not isinstance(token, str) or not token
                or not isinstance(key, str) or not key):
            raise DesktopLinkError("O PC nao reconheceu este aparelho. Pareie novamente.")
        self.token = token
        self.pairing_key = key
        self.device_token = device_token
        return True

    def send_command(self, command: str) -> str:
        text = " ".join(str(command or "").split())
        if not self.token or not self.pairing_key:
            raise DesktopLinkError("Conecte o Jarvis ao PC antes de enviar comandos.")
        if not text:
            raise DesktopLinkError("Digite um comando para o PC.")
        if len(text) > self.MAX_COMMAND_CHARS:
            raise DesktopLinkError("O comando é muito longo.")
        encrypted = self.crypto.encrypt(self.pairing_key, text)
        try:
            result = self._request("/api/command", {"enc": encrypted}, self.token)
        except DesktopLinkError:
            if not self.device_token:
                raise
            # Session token expired (app/PC restart): mint a fresh one from
            # the remembered device and retry the send exactly once.
            self.reconnect(self.device_token)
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

    @staticmethod
    def _is_retryable_status_error(error: DesktopLinkError) -> bool:
        """Retry only read-only status checks for transient transport/server failures."""
        message = str(error).casefold()
        return (
            "pc indisponivel" in message
            or "respondeu com erro http 5" in message
            or "http 408" in message
            or "http 425" in message
            or "muitas tentativas" in message
        )

    def wait_for_command(self, command_id: str, timeout: float = 12.0,
                         on_status=None) -> dict:
        deadline = time.monotonic() + max(0.0, min(float(timeout), 150.0))
        latest = {"command_id": command_id, "status": "queued"}
        previous_status = None
        retry_delay = 0.4
        while True:
            try:
                latest = self.get_command_status(command_id)
                retry_delay = 0.4
            except DesktopLinkError as exc:
                if not self._is_retryable_status_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        **latest,
                        "command_id": command_id,
                        "status": "connection_lost",
                        "message": (
                            "A conexão com o PC foi interrompida durante a consulta. "
                            "O comando não foi reenviado e pode continuar em execução no PC."
                        ),
                        "connection_error": str(exc),
                    }
                time.sleep(min(retry_delay, remaining))
                retry_delay = min(retry_delay * 1.7, 2.5)
                continue

            status = latest.get("status")
            if status != previous_status:
                previous_status = status
                if on_status is not None:
                    try:
                        on_status(dict(latest))
                    except Exception:
                        # A UI observer must never interrupt command tracking.
                        pass
            if status in ("completed", "failed", "timeout"):
                return latest
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return latest
            time.sleep(min(0.6, remaining))

    def close(self) -> None:
        self.token = ""
        self.pairing_key = ""
        self.device_token = ""
