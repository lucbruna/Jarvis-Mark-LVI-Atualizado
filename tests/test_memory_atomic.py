import json

import pytest

from memory import memory_manager


def _use_temp_store(monkeypatch, tmp_path):
    path = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", path)
    return path


def test_save_memory_writes_valid_json_atomically(monkeypatch, tmp_path):
    path = _use_temp_store(monkeypatch, tmp_path)

    memory_manager.save_memory({
        "identity": {"language": {"value": "Português", "updated": "2026-12-22"}},
    })

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["identity"]["language"]["value"] == "Português"
    assert list(tmp_path.glob("long_term.json.*.tmp")) == []


def test_failed_replace_keeps_previous_memory_intact(monkeypatch, tmp_path):
    path = _use_temp_store(monkeypatch, tmp_path)
    original = '{"notes": {"safe": {"value": "keep me"}}}'
    path.write_text(original, encoding="utf-8")

    def fail_replace(_source, _destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(memory_manager.os, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        memory_manager.save_memory({"notes": {"new": "value"}})

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("long_term.json.*.tmp")) == []


def test_session_summaries_use_atomic_store(monkeypatch, tmp_path):
    path = _use_temp_store(monkeypatch, tmp_path)

    memory_manager.save_session_summary("Session survived safely", language="pt-BR")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["sessions"][-1]["summary"] == "Session survived safely"

    popped = memory_manager.pop_last_session()
    assert popped["summary"] == "Session survived safely"
    assert json.loads(path.read_text(encoding="utf-8"))["sessions"] == []
    assert list(tmp_path.glob("long_term.json.*.tmp")) == []
