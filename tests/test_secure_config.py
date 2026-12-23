"""api_keys.json cifrado em repouso, com migração transparente do formato legado."""
from __future__ import annotations

import json

from core import secure_config as sc


def test_roundtrip_encrypt_decrypt(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "KEY_PATH", tmp_path / ".jarvis.key")
    secret = "AIzaSy-super-secret-key-123456"
    token = sc.encrypt_text(secret)
    assert token.startswith("fernet:")
    assert secret not in token
    assert sc.decrypt_text(token) == secret
    assert sc.decrypt_text("legacy-plain-value") == "legacy-plain-value"


def test_write_and_read_config_encrypted(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "KEY_PATH", tmp_path / ".jarvis.key")
    target = tmp_path / "api_keys.json"
    data = {"gemini_api_key": "AIzaSy-top-secret", "assistant_name": "JARVIS"}
    sc.write_config(data, target)

    raw = target.read_text(encoding="utf-8")
    assert sc.ENVELOPE_KEY in raw
    assert "AIzaSy-top-secret" not in raw
    assert sc.is_encrypted_file(target) is True
    assert sc.read_config(target) == data


def test_legacy_plaintext_is_read_and_migrated_on_write(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "KEY_PATH", tmp_path / ".jarvis.key")
    target = tmp_path / "api_keys.json"
    legacy = {"gemini_api_key": "old-plain-key", "voice_name": "Kore"}
    target.write_text(json.dumps(legacy, indent=4), encoding="utf-8")

    assert sc.is_encrypted_file(target) is False
    assert sc.read_config(target) == legacy
    merged = dict(legacy, assistant_name="MARK LVI")
    sc.write_config(merged, target)
    assert sc.is_encrypted_file(target) is True
    assert "old-plain-key" not in target.read_text(encoding="utf-8")
    assert sc.read_config(target) == merged


def test_config_manager_uses_encrypted_store(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "KEY_PATH", tmp_path / ".jarvis.key")
    import memory.config_manager as cm

    target = tmp_path / "api_keys.json"
    monkeypatch.setattr(cm, "CONFIG_FILE", target)
    cm.save_api_keys("AIzaSy-cm-secret")
    assert "AIzaSy-cm-secret" not in target.read_text(encoding="utf-8")
    assert cm.load_api_keys()["gemini_api_key"] == "AIzaSy-cm-secret"
    cm.save_provider_config("openai", {"api_key": "sk-provider-secret"})
    assert "sk-provider-secret" not in target.read_text(encoding="utf-8")
    assert cm.get_provider_config("openai")["api_key"] == "sk-provider-secret"
