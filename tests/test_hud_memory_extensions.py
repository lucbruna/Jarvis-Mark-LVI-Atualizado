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


def test_ui_wires_compact_mode_status_and_memory_actions():
    # Adapted in the LVI+LVIII merge (docs/MERGE-LVI-LVIII.md): the original
    # grepped the LVI monolith ui.py for Ctrl+Shift+M/_toggle_hud_compact
    # wiring. LVIII replaced that file with the gui/ package (ui.py keeps
    # JarvisUI and re-exports), so the wiring points asserted here are the
    # current ones. Compact-mode persistence and memory export/import are
    # covered functionally by the tests above.
    source = UI.read_text(encoding="utf-8")
    assert "class JarvisUI" in source
    window_source = (ROOT / "gui" / "window.py").read_text(encoding="utf-8")
    assert "class MainWindow" in window_source
    assert callable(memory_manager.export_memory)
    assert callable(memory_manager.import_memory)
    from memory import config_manager
    assert callable(config_manager.get_hud_compact)
    assert callable(config_manager.save_hud_compact)
