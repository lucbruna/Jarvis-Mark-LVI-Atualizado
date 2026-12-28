"""Regression tests for durable session-memory writes."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from memory import memory_manager


def test_save_session_summary_preserves_existing_data_and_appends(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    memory_manager.save_memory({"notes": {"keep": {"value": "existing"}}})

    memory_manager.save_session_summary("The user tested desktop control.", "Português")

    data = json.loads(store.read_text(encoding="utf-8"))
    assert data["notes"]["keep"]["value"] == "existing"
    assert data["sessions"][-1]["summary"] == "The user tested desktop control."
    assert data["sessions"][-1]["language"] == "Português"


def test_failed_atomic_replace_keeps_previous_memory(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    memory_manager.save_memory({"notes": {"keep": {"value": "old"}}})
    original = store.read_text(encoding="utf-8")

    def fail_replace(_source, _destination):
        raise OSError("simulated disk replace failure")

    monkeypatch.setattr("os.replace", fail_replace)
    with pytest.raises(OSError, match="simulated"):
        memory_manager.save_memory({"notes": {"keep": {"value": "new"}}})

    assert store.read_text(encoding="utf-8") == original
    assert not store.with_name(store.name + ".tmp").exists()


def test_pop_last_session_uses_atomic_store_writer(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    memory_manager.save_session_summary("saved session", "Português")

    popped = memory_manager.pop_last_session()

    assert popped["summary"] == "saved session"
    assert json.loads(store.read_text(encoding="utf-8"))["sessions"] == []


def test_concurrent_memory_updates_do_not_overwrite_each_other(monkeypatch, tmp_path):
    store = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", store)
    workers = 16
    barrier = Barrier(workers)

    def update(index):
        barrier.wait()
        memory_manager.update_memory({
            "notes": {f"parallel_{index}": f"value_{index}"}
        })

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(update, range(workers)))

    data = json.loads(store.read_text(encoding="utf-8"))
    assert {
        key: entry["value"]
        for key, entry in data["notes"].items()
        if key.startswith("parallel_")
    } == {
        f"parallel_{index}": f"value_{index}"
        for index in range(workers)
    }
