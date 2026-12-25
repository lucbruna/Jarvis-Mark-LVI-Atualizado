"""Testes do modo compacto do HUD, indicadores e export/import de memória."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from memory import memory_manager

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui.py"


def test_memory_export_import_round_trip(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    memory_manager.save_memory({
        "identity": {"name": {"value": "Luciano", "updated": "2026-01-01"}},
        "notes": {"projeto": {"value": "Mark LVI", "updated": "2026-01-02"}},
    })
    exported = memory_manager.export_memory(tmp_path / "backup.json")
    assert exported.exists()
    data = json.loads(exported.read_text(encoding="utf-8"))
    assert data["identity"]["name"]["value"] == "Luciano"

    store.unlink()
    count = memory_manager.import_memory(exported)
    assert count == 2
    assert memory_manager.load_memory()["identity"]["name"]["value"] == "Luciano"
    # Reimportar sem alterações não duplica entradas.
    assert memory_manager.import_memory(exported) == 0


def test_memory_import_merge_and_rejects_malformed(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    memory_manager.remember("cidade", "São Paulo", "identity")

    incoming = tmp_path / "in.json"
    incoming.write_text(json.dumps({
        "notes": {"nova": {"value": "Valor novo"}},
        "identity": {"cidade": {"value": "Campinas"}},
        "api_keys": {"gemini": "SEGREDO"},
    }), encoding="utf-8")
    count = memory_manager.import_memory(incoming, merge=True)
    assert count == 2
    mem = memory_manager.load_memory()
    assert mem["identity"]["cidade"]["value"] == "Campinas"
    assert mem["notes"]["nova"]["value"] == "Valor novo"
    assert "api_keys" not in mem
    assert "SEGREDO" not in store.read_text(encoding="utf-8")

    for payload in ("[]", '{"api_keys": {"a": "b"}}', "{corrupt"):
        bad = tmp_path / "bad.json"
        bad.write_text(payload, encoding="utf-8")
        with pytest.raises(ValueError):
            memory_manager.import_memory(bad)


def test_compact_toggle_persists(monkeypatch, tmp_path):
    from memory import config_manager
    cfg = tmp_path / "api_keys.json"
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg)
    from core import secure_config
    monkeypatch.setattr(config_manager, "load_api_keys",
                        lambda: secure_config.read_config(cfg))
    assert config_manager.get_hud_compact() is False
    config_manager.save_hud_compact(True)
    assert config_manager.get_hud_compact() is True
    config_manager.save_hud_compact(False)
    assert config_manager.get_hud_compact() is False


def test_hud_defaults_to_software_3d_reactor():
    from memory import config_manager
    import inspect
    source = inspect.getsource(config_manager.get_hud_style)
    assert 'get("hud_style", "ultra3d")' in source
    assert 'else "ultra3d"' in source


def test_ui_wires_compact_mode_status_and_memory_actions():
    source = UI.read_text(encoding="utf-8")
    assert "Ctrl+Shift+M" in source
    assert "def _toggle_hud_compact" in source
    assert "self.compact = get_hud_compact()" in source
    assert "def _refresh_status_line" in source
    assert "PROVIDER:" in source and "AGENT:" in source
    assert "EXPORTAR" in source and "IMPORTAR" in source
    assert "memory_manager.export_memory(path)" in source
    assert "memory_manager.import_memory(path, merge=True)" in source
    assert "def _edit_entry" in source
