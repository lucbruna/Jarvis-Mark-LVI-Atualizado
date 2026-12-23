"""Cifra em repouso para config/api_keys.json (e segredos em geral).

O arquivo de configuração guarda chaves de API, credenciais de provedores e
tokens de plugins. Antes ficava em texto plano; agora é gravado como um
envelope JSON cifrado:

    {"__jarvis_encrypted__": "fernet:<base64>"}   # ou "dpapi:<base64>"

A criptografia usa Fernet (``cryptography``, já dependência do projeto) com uma
chave de máquina de 32 bytes em ``config/.jarvis.key``; no Windows, se
``cryptography`` não estiver disponível, usa DPAPI do usuário atual. A chave
nunca sai da máquina e o arquivo é ignorado pelo git.

Compatibilidade: ``read_config()`` aceita tanto o envelope cifrado quanto o
JSON em texto plano de instalações antigas. A primeira escrita migra o arquivo
automaticamente para o formato cifrado, sem exigir nenhuma ação do usuário.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

def _runtime_base_dir() -> Path:
    """Use the persistent install directory in frozen/compiled builds.

    In one-file builds __file__ may point into a temporary extraction folder.
    The Fernet key must live beside the user's persistent config, never inside
    that disposable directory.
    """
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _runtime_base_dir()
CONFIG_DIR = BASE_DIR / "config"
DEFAULT_CONFIG_FILE = CONFIG_DIR / "api_keys.json"
BACKUP_DIR = CONFIG_DIR / "backups"
KEY_PATH = CONFIG_DIR / ".jarvis.key"
ENVELOPE_KEY = "__jarvis_encrypted__"
MAX_BACKUPS = 5
_IO_LOCK = threading.RLock()


def _unique_tmp(path: Path) -> Path:
    """Arquivo temporário único na mesma pasta, seguro para escrita concorrente."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    return Path(name)


class ConfigCryptoError(RuntimeError):
    """Não foi possível cifrar/decifrar a configuração com segurança."""


def _restrict_permissions(path: Path) -> None:
    """Restringe a chave ao usuário atual (POSIX 0600 + icacls no Windows)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt":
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
    """Lê (ou cria, atomically) a chave local de 32 bytes."""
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


def _dpapi_encrypt(raw: bytes) -> str:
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


def _dpapi_decrypt(stored: str) -> bytes:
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
    if not crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None,
                                      None, 0, ctypes.byref(dst)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        crypt32.CryptFreeBlob.argtypes = [ctypes.POINTER(_DATA_BLOB)]
        crypt32.CryptFreeBlob(ctypes.byref(dst))


def encrypt_text(secret: str) -> str:
    """Cifra um texto com Fernet (preferencial) ou DPAPI no Windows."""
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
            return _dpapi_encrypt(secret.encode("utf-8"))
        except Exception:
            pass
    raise ConfigCryptoError(
        "Não é possível cifrar a configuração: instale cryptography "
        "(pip install cryptography) ou execute no Windows com DPAPI."
    )


def decrypt_text(stored: str) -> str:
    """Decifra um texto produzido por ``encrypt_text``.

    Formatos sem prefixo são devolvidos como estão (compatibilidade com valores
    legados não cifrados). falha de decifragem levanta ConfigCryptoError.
    """
    if not stored:
        return ""
    if stored.startswith("fernet:"):
        try:
            from cryptography.fernet import Fernet
            return Fernet(base64.urlsafe_b64encode(_machine_key()))\
                .decrypt(stored[7:].encode("ascii")).decode("utf-8")
        except Exception as exc:
            raise ConfigCryptoError("Falha ao decifrar configuração Fernet.") from exc
    if stored.startswith("dpapi:") and os.name == "nt":
        try:
            return _dpapi_decrypt(stored).decode("utf-8")
        except Exception as exc:
            raise ConfigCryptoError("Falha ao decifrar configuração DPAPI.") from exc
    return stored


def is_encrypted_file(path: Path | str | None = None) -> bool:
    """True se o arquivo está no envelope cifrado atual."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return isinstance(data, dict) and ENVELOPE_KEY in data
    except Exception:
        return False


def read_config(path: Path | str | None = None) -> dict:
    """Lê a configuração, aceitando envelope cifrado ou JSON legado em texto plano."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigCryptoError(f"Configuração inválida: {target.name}") from exc
    if not isinstance(data, dict):
        return {}
    if ENVELOPE_KEY in data:
        plain = decrypt_text(str(data[ENVELOPE_KEY]))
        decoded = json.loads(plain)
        if not isinstance(decoded, dict):
            raise ConfigCryptoError("Conteúdo cifrado inválido.")
        return decoded
    return data


def _backup_dir_for(target: Path) -> Path:
    """Backups ficam sempre em config/backups, nunca junto ao arquivo ativo."""
    return BACKUP_DIR if target.parent.resolve() == CONFIG_DIR.resolve() \
        else target.parent / "backups"


def list_backups(path: Path | str | None = None) -> list[Path]:
    """Backups cifrados existentes, do mais antigo ao mais recente."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    folder = _backup_dir_for(target)
    try:
        prefix = target.stem + "."
        files = [p for p in folder.iterdir()
                 if p.is_file() and p.name.startswith(prefix)
                 and p.name.endswith(".enc")]
        return sorted(files, key=lambda p: (p.stat().st_mtime, p.name))
    except Exception:
        return []


def _backup_existing(target: Path) -> None:
    """Cifra o arquivo anterior antes de substituí-lo; mantém no máximo 5."""
    if not target.exists():
        return
    try:
        previous = read_config(target)
        folder = _backup_dir_for(target)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = (time.strftime("%Y%m%d_%H%M%S")
                 + f"_{time.time_ns() % 1_000_000_000:09d}")
        name = f"{target.stem}.{stamp}.enc"
        backup = folder / name
        envelope = {ENVELOPE_KEY: encrypt_text(
            json.dumps(previous, indent=4, ensure_ascii=False)
        )}
        tmp = _unique_tmp(backup)
        try:
            tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            _restrict_permissions(tmp)
            os.replace(tmp, backup)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        backups = list_backups(target)
        for old in backups[:-MAX_BACKUPS]:
            try:
                old.unlink()
            except OSError:
                pass
    except Exception:
        # Um backup que falhou nunca impede a gravação da configuração atual.
        pass


def _write_envelope(target: Path, data: dict) -> None:
    """Grava o envelope cifrado atomicamente, sem criar backup (interno)."""
    with _IO_LOCK:
        envelope = {ENVELOPE_KEY: encrypt_text(
            json.dumps(data, indent=4, ensure_ascii=False)
        )}
        tmp = _unique_tmp(target)
        try:
            tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            _restrict_permissions(tmp)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


def write_config(data: dict, path: Path | str | None = None) -> None:
    """Grava a configuração sempre cifrada, de forma atômica, com backup cifrado."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    with _IO_LOCK:
        _backup_existing(target)
        _write_envelope(target, data)


def restore_backup(backup_path: Path | str, path: Path | str | None = None) -> None:
    """Restaura um backup cifrado para o arquivo ativo, sem gerar novo backup."""
    backup = Path(backup_path)
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    if not backup.exists():
        raise FileNotFoundError(f"Backup não encontrado: {backup.name}")
    with _IO_LOCK:
        data = read_config(backup)
        if not isinstance(data, dict):
            raise ConfigCryptoError("Backup inválido.")
        _write_envelope(target, data)
