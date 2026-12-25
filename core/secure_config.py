"""
core/secure_config.py - config encryption (Mark LVI Atualizado, merged) +
read_config() compatibility shim for fork plugins (Mark LVIII).

MERGE NOTE (LVI Atualizado + LVIII)
    Two designs met here, and both are kept, each where it is safe:

    * LVIII keeps ``config/api_keys.json`` as plain JSON because ~15 modules
      (core/gemini.py, actions/*, dashboard/server.py, gui/*) read that file
      directly with json.loads and expect plain values. Encrypting the whole
      file (the LVI fork's design) would silently break every one of them,
      so the no-path behaviour below is the LVIII shim, unchanged:
      read_config() answers from LVIII's own store (top-level keys win,
      plugin_config namespaces flattened underneath) and write_config()
      merges top-level keys via update_config() without ever rewriting the
      whole file.

    * The LVI fork's at-rest encryption is merged in for explicit-path use:
      encrypt_text()/decrypt_text() (Fernet with the 32-byte machine key in
      config/.jarvis.key, DPAPI fallback on Windows), the
      {"__jarvis_encrypted__": "fernet:<base64>"} envelope, encrypted
      rotating backups, and read_config(path)/write_config(data, path)
      against an explicitly given file. Reading accepts both the envelope
      and legacy plain JSON; writing always migrates to the envelope.

    Security verdict (see docs/MERGE-LVI-LVIII.md): LVIII's store semantics
    plus LVI's crypto, instead of either one's trade-off alone.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
DEFAULT_CONFIG_FILE = CONFIG_DIR / "api_keys.json"
BACKUP_DIR = CONFIG_DIR / "backups"
KEY_PATH = CONFIG_DIR / ".jarvis.key"
ENVELOPE_KEY = "__jarvis_encrypted__"
MAX_BACKUPS = 5
_IO_LOCK = threading.RLock()


class ConfigCryptoError(RuntimeError):
    """Kept for API compatibility with the fork's secure_config module."""


def _unique_tmp(path: Path) -> Path:
    """Arquivo temporário único na mesma pasta, seguro para escrita concorrente."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    return Path(name)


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
        ctypes.POINTER(_DATA_BLOB), ctypes.LPWSTR,
        ctypes.POINTER(_DATA_BLOB), ctypes.HANDLE,
        ctypes.POINTER(_DATA_BLOB), ctypes.DWORD,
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
        ctypes.POINTER(_DATA_BLOB), ctypes.HANDLE,
        ctypes.POINTER(_DATA_BLOB), ctypes.DWORD,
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
    legados não cifrados). Falha de decifragem levanta ConfigCryptoError.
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


def _read_explicit(path: Path) -> dict:
    """Explicit-path read: envelope (decrypted) or legacy plain JSON; {} when
    unreadable. Never raises - plugins must not die on a missing file."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if ENVELOPE_KEY in data:
        try:
            decoded = json.loads(decrypt_text(str(data[ENVELOPE_KEY])))
        except Exception:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return data


def _backup_existing(target: Path) -> None:
    """Cifra o arquivo anterior antes de substituí-lo; mantém no máximo 5."""
    if not target.exists():
        return
    try:
        previous = _read_explicit(target)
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


def restore_backup(backup_path: Path | str, path: Path | str | None = None) -> None:
    """Restaura um backup cifrado para o arquivo ativo, sem gerar novo backup."""
    backup = Path(backup_path)
    target = Path(path) if path is not None else DEFAULT_CONFIG_FILE
    if not backup.exists():
        raise FileNotFoundError(f"Backup não encontrado: {backup.name}")
    with _IO_LOCK:
        data = _read_explicit(backup)
        _write_envelope(target, data)


def read_config(path: Optional[Path | str] = None) -> dict:
    """The full configuration dict fork-era plugins expect.

    With no path: LVIII's own config (see module docstring for the merge).
    With a path: that file's contents - decrypted when it is in the
    __jarvis_encrypted__ envelope, plain JSON otherwise ({} when unreadable),
    matching the fork's signature for callers that pass an explicit file.
    """
    if path is not None:
        return _read_explicit(Path(path))
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys() or {}
    except Exception:
        return {}
    out: dict = {}
    pc = cfg.get("plugin_config")
    if isinstance(pc, dict):
        for ns in sorted(pc):
            vals = pc[ns]
            if isinstance(vals, dict):
                for k, v in vals.items():
                    out.setdefault(k, v)
    out.update(cfg)          # top-level keys win; plugin_config stays nested too
    return out


def write_config(data: dict, path: Optional[Path | str] = None) -> None:
    """Persist top-level keys.

    With no path they merge into LVIII's config via update_config(); the
    nested plugin_config block is never written from here, so a plugin cannot
    clobber other plugins' settings. With an explicit path they are written
    as the encrypted envelope (with an encrypted backup of the previous
    file), as in the Mark LVI fork.
    """
    if not isinstance(data, dict):
        return
    if path is not None:
        target = Path(path)
        with _IO_LOCK:
            _backup_existing(target)
            _write_envelope(target, data)
        return
    try:
        from memory.config_manager import update_config
        update_config(**{k: v for k, v in data.items() if k != "plugin_config"})
    except Exception:
        pass
