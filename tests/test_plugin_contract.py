"""The plugin contract: size limit, trust ledger, timeout, and plugin_api.

These tests never import a real plugin and never touch the user's ledger: the
plugins folder and config folder both live in a temporary directory.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from core import paths
from core import plugin_loader


PLUGIN_SRC = '''
PLUGIN = {{"name": "{name}", "description": "Test plugin {name}.",
          "parameters": {{"type": "OBJECT", "properties": {{}}}}}}
{extra}

def run(parameters, player=None, session_memory=None):
    return "ran {name}"
'''


def _write(folder: Path, filename: str, name: str, extra: str = "") -> Path:
    path = folder / filename
    path.write_text(PLUGIN_SRC.format(name=name, extra=extra), encoding="utf-8")
    return path


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """A plugins folder and a config folder of our own."""
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    config_dir = tmp_path / "config"
    monkeypatch.setattr(paths, "config_dir", lambda: config_dir)
    logging: list[str] = []
    notes: list[str] = []
    return {"dir": plugins_dir, "config": config_dir, "logs": logging, "notes": notes}


def _discover(sandbox, monkeypatch, strict: bool = False):
    import memory.config_manager as cm
    monkeypatch.setattr(cm, "load_api_keys",
                        lambda: {"plugin_review_strict": strict})
    return plugin_loader.discover_plugins(
        sandbox["dir"], set(),
        logger=sandbox["logs"].append, notify=sandbox["notes"].append)


def test_first_run_records_every_file_as_approved(sandbox, monkeypatch):
    _write(sandbox["dir"], "alpha.py", "alpha")
    _write(sandbox["dir"], "beta.py", "beta")

    registry = _discover(sandbox, monkeypatch)

    assert registry.has("alpha") and registry.has("beta")
    assert registry.reviews_pending() == []
    ledger = plugin_loader.read_trust()
    assert set(ledger["files"]) == {"alpha.py", "beta.py"}
    assert all(entry["approved"] for entry in ledger["files"].values())
    assert all(len(entry["sha256"]) == 64 for entry in ledger["files"].values())


def test_new_file_starts_switched_off_until_approved(sandbox, monkeypatch):
    _write(sandbox["dir"], "alpha.py", "alpha")
    _discover(sandbox, monkeypatch)          # baseline of one file

    _write(sandbox["dir"], "gamma.py", "gamma")
    registry = _discover(sandbox, monkeypatch)

    pending = registry.reviews_pending()
    assert [item["name"] for item in pending] == ["gamma"]
    assert pending[0]["reason"] == "new"

    message = registry.run("gamma", {})
    assert "approval" in message.lower()

    assert registry.approve("gamma") is True
    assert registry.run("gamma", {}) == "ran gamma"
    assert plugin_loader.read_trust()["files"]["gamma.py"]["approved"] is True


def test_changed_file_is_flagged_and_runs_by_default(sandbox, monkeypatch):
    path = _write(sandbox["dir"], "alpha.py", "alpha")
    _discover(sandbox, monkeypatch)

    path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    registry = _discover(sandbox, monkeypatch)

    record = registry._plugins["alpha"]
    assert record.review == "changed"
    assert record.approved is True
    assert registry.run("alpha", {}) == "ran alpha"


def test_changed_file_is_blocked_in_strict_mode(sandbox, monkeypatch):
    path = _write(sandbox["dir"], "alpha.py", "alpha")
    _discover(sandbox, monkeypatch)

    path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    registry = _discover(sandbox, monkeypatch, strict=True)

    assert registry._plugins["alpha"].review == "changed"
    assert registry._plugins["alpha"].approved is False
    assert "approval" in registry.run("alpha", {}).lower()


def test_oversized_file_is_rejected_before_import(sandbox, monkeypatch):
    big = sandbox["dir"] / "huge.py"
    big.write_text("#" * (plugin_loader.MAX_PLUGIN_BYTES + 1), encoding="utf-8")

    registry = _discover(sandbox, monkeypatch)

    assert not registry.has("huge")
    listing = [row for row in registry.list_for_ui() if row["file"] == "huge.py"]
    assert listing and "512 KB" in listing[0]["error"]


def test_run_stops_waiting_at_the_declared_timeout(sandbox, monkeypatch):
    _write(sandbox["dir"], "slow.py", "slow",
           extra='PLUGIN["timeout"] = 0.2')
    (sandbox["dir"] / "slow.py").write_text(
        (sandbox["dir"] / "slow.py").read_text(encoding="utf-8").replace(
            'return "ran slow"', "import time; time.sleep(3); return 'ran slow'"),
        encoding="utf-8")

    registry = _discover(sandbox, monkeypatch)
    started = time.monotonic()
    message = registry.run("slow", {})
    elapsed = time.monotonic() - started

    assert elapsed < 2.0, "the caller waited for a plugin past its deadline"
    assert "still working" in message
    assert registry._plugins["slow"].timeout_s == pytest.approx(0.2)


def test_run_can_run_inline_on_the_caller_thread(sandbox, monkeypatch):
    _write(sandbox["dir"], "inline.py", "inline", extra='PLUGIN["inline"] = True')
    registry = _discover(sandbox, monkeypatch)

    assert registry._plugins["inline"].inline is True
    assert registry.run("inline", {}) == "ran inline"


def test_plugin_api_ask_returns_default_when_the_model_is_gone(monkeypatch):
    from core import gemini, plugin_api

    def boom(*_args, **_kwargs):
        raise RuntimeError("no key")

    monkeypatch.setattr(gemini, "text", boom)
    assert plugin_api.ask("hello", default="fallback") == "fallback"
    assert plugin_api.ask("   ") == ""


def test_plugin_api_confirm_refuses_without_an_interface():
    from core import confirm, plugin_api

    monkeypatch_show = getattr(confirm, "_show_cb", "missing")
    confirm._show_cb = None
    try:
        ran: list[int] = []
        message = plugin_api.confirm_request("Delete 3 files", lambda: ran.append(1) or "done")
        assert "cannot confirm" in message.lower()
        assert ran == [], "the action ran with no one to confirm it"
    finally:
        if monkeypatch_show != "missing":
            confirm._show_cb = monkeypatch_show
