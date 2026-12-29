"""Testes offline da atualização automática incremental (core/updater.py).

Nenhum teste acessa a internet, altera o clone real nem grava em config/.
Usa repositório git temporário com remote bare local e mocks de HTTP.
"""
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import updater
from plugins import updater as updater_plugin


def _git(args, cwd):
    res = updater._run([
        "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        *args,
    ], cwd=cwd)
    assert res.returncode == 0, f"git {' '.join(args)}: {res.stderr}"
    return res.stdout.strip()


@pytest.fixture
def source_repo(monkeypatch, tmp_path):
    """Clone git local com origin/main em bare remote."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    pub = tmp_path / "publisher"
    _git(["init", "--bare", "-b", "main", str(remote)], tmp_path)
    _git(["clone", str(remote), str(work)], tmp_path)
    (work / "requirements.txt").write_text("requests>=2.31,<3\n", encoding="utf-8")
    (work / "app.py").write_text("VERSION = 1\n", encoding="utf-8")
    _git(["add", "."], work)
    _git(["commit", "-m", "v1"], work)
    _git(["push", "-u", "origin", "main"], work)

    monkeypatch.setattr(updater, "BASE_DIR", work)
    monkeypatch.setattr(updater, "CONFIG_PATH", tmp_path / "config" / "updater.json")
    return {"remote": remote, "work": work, "pub": pub}


def _publish_change(repo, filename, content):
    pub = repo["remote"].parent / f"publisher_{hashlib.sha256(content.encode('utf-8')).hexdigest()[:8]}"
    _git(["clone", str(repo["remote"]), str(pub)], repo["remote"].parent)
    target = pub / filename
    target.write_text(content, encoding="utf-8")
    _git(["add", filename], pub)
    _git(["commit", "-m", "v2"], pub)
    _git(["push", "origin", "main"], pub)


def test_source_checkout_applies_fast_forward_only(source_repo, monkeypatch):
    before = updater._local_head(source_repo["work"])
    _publish_change(source_repo, "app.py", "VERSION = 2\n")

    info = updater.check_for_update()
    assert info["available"] is True
    assert info["mode"] == "source"
    assert info["latest"] != before

    res = updater.apply_update()
    assert res["ok"] is True
    assert res["changed"] is True
    assert res["restart_required"] is True
    assert res["requirements_updated"] is False
    assert (source_repo["work"] / "app.py").read_text(encoding="utf-8") == "VERSION = 2\n"
    assert updater._local_head(source_repo["work"]) == info["latest"]

    # Um segundo ciclo não altera nada.
    again = updater.apply_update()
    assert again["changed"] is False


def test_requirements_change_triggers_pip_only_once(source_repo, monkeypatch):
    calls = []
    real_run = updater._run

    def spy(args, *a, **kw):
        if len(args) > 2 and args[:3] == [sys.executable, "-m", "pip"]:
            calls.append(args)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return real_run(args, *a, **kw)

    monkeypatch.setattr(updater, "_run", spy)
    _publish_change(source_repo, "app.py", "VERSION = 2\n")
    assert updater.apply_update()["changed"] is True
    assert calls == []

    _publish_change(source_repo, "requirements.txt", "requests>=2.31,<3\nbsdiff4>=1.2,<2\n")
    res = updater.apply_update()
    assert res["changed"] is True
    assert res["requirements_updated"] is True
    assert len(calls) == 1
    assert "install" in calls[0]


def test_dirty_worktree_is_never_discarded(source_repo, monkeypatch):
    _publish_change(source_repo, "app.py", "VERSION = 2\n")
    (source_repo["work"] / "app.py").write_text("MINHA EDICAO LOCAL\n", encoding="utf-8")
    res = updater.apply_update()
    assert res["ok"] is False
    assert res["changed"] is False
    assert "alterações locais" in res["message"]
    assert (source_repo["work"] / "app.py").read_text(encoding="utf-8") == "MINHA EDICAO LOCAL\n"
    src = (ROOT / "core" / "updater.py").read_text(encoding="utf-8")
    for forbidden in ("reset --hard", "git clean", "checkout -f", "rmtree"):
        assert forbidden not in src


def test_offline_check_returns_none_without_raising(source_repo, monkeypatch):
    monkeypatch.setattr(updater, "_remote_head", lambda *a, **kw: "")
    assert updater.check_for_update() is None
    assert updater.check_once() is None


def _frozen_fixture(monkeypatch, tmp_path, old_bytes, new_bytes, patch_bytes,
                    manifest=None):
    exe = tmp_path / "Mark-LVI.exe"
    exe.write_bytes(old_bytes)
    old_sha = hashlib.sha256(old_bytes).hexdigest()
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    delta = {
        "from": old_sha, "to": new_sha,
        "name": f"patch-{old_sha[:12]}-{new_sha[:12]}.bin",
        "sha256": hashlib.sha256(patch_bytes).hexdigest(),
        "size": len(patch_bytes),
    }
    if manifest is None:
        manifest = {
            "version": "1.0.1", "tag": "v1.0.1", "exe_name": "Mark-LVI.exe",
            "exe_sha256": new_sha, "exe_size": len(new_bytes), "deltas": [delta],
        }
    urls = {
        f"https://patch.local/{delta['name']}": patch_bytes,
        "https://patch.local/Mark-LVI.exe": new_bytes,
    }
    monkeypatch.setattr(updater, "_is_git_checkout", lambda *a, **kw: False)
    monkeypatch.setattr(updater, "_current_exe", lambda *a, **kw: exe)
    monkeypatch.setattr(updater, "_config", lambda: {"auto_apply": True,
                                                    "check_interval_hours": 24})

    def fake_release_info(timeout=15.0):
        return {
            "tag": "v1.0.1", "manifest": manifest,
            "exe_asset": {"name": "Mark-LVI.exe",
                          "browser_download_url": "https://patch.local/Mark-LVI.exe"},
        }

    def fake_http_json(url, timeout=15.0):
        if url.endswith("/releases/latest"):
            return {"assets": [
                {"name": updater.MANIFEST_NAME, "browser_download_url": "https://patch.local/manifest.json"},
                {"name": delta["name"], "browser_download_url": f"https://patch.local/{delta['name']}"},
                {"name": "Mark-LVI.exe", "browser_download_url": "https://patch.local/Mark-LVI.exe"},
            ]}
        return manifest

    def fake_http_get(url, timeout=15.0, accept="application/json"):
        return urls[url]

    applied = []
    monkeypatch.setattr(updater, "_release_info", fake_release_info)
    monkeypatch.setattr(updater, "_http_json", fake_http_json)
    monkeypatch.setattr(updater, "_http_get", fake_http_get)
    monkeypatch.setattr(updater, "_schedule_replace",
                        lambda path, data: applied.append(data))
    return {"exe": exe, "old_sha": old_sha, "new_sha": new_sha,
            "delta": delta, "applied": applied, "urls": urls}


def test_frozen_delta_bsdiff_verifies_sha256(monkeypatch, tmp_path):
    import bsdiff4
    old = b"MARK-LVI-1.0.0" + bytes(range(256)) * 40
    new = b"MARK-LVI-1.0.1" + bytes(range(256)) * 40 + b"increment"
    patch = bsdiff4.diff(old, new)
    fx = _frozen_fixture(monkeypatch, tmp_path, old, new, patch)

    info = updater.check_for_update()
    assert info["available"] is True
    assert info["delta_available"] is True
    res = updater.apply_update()
    assert res["ok"] is True
    assert res["delta_applied"] is True
    assert fx["applied"] == [new]
    assert len(fx["urls"]) == 2  # somente o patch foi baixado


def test_corrupted_patch_falls_back_to_full_exe(monkeypatch, tmp_path):
    import bsdiff4
    old = b"MARK-LVI-1.0.0" + bytes(range(256)) * 40
    new = b"MARK-LVI-1.0.1" + bytes(range(256)) * 40 + b"increment"
    patch = bsdiff4.diff(old, new)
    fx = _frozen_fixture(monkeypatch, tmp_path, old, new, b"PATCH CORROMPIDO")
    res = updater.apply_update()
    assert res["ok"] is True
    assert res["delta_applied"] is False
    assert fx["applied"] == [new]


def test_full_exe_sha256_mismatch_is_rejected(monkeypatch, tmp_path):
    old = b"MARK-LVI-1.0.0"
    new = b"MARK-LVI-1.0.1"
    fx = _frozen_fixture(monkeypatch, tmp_path, old, new, b"wrong")
    fx["urls"]["https://patch.local/Mark-LVI.exe"] = b"EXE ADULTERADO"
    res = updater.apply_update()
    assert res["ok"] is False
    assert "SHA-256" in res["message"]
    assert fx["applied"] == []


def test_run_once_respects_auto_apply_opt_out(source_repo, monkeypatch):
    logs = []
    ui = type("UI", (), {"write_log": logs.append})()
    _publish_change(source_repo, "app.py", "VERSION = 2\n")
    res = updater.run_once(ui=ui, auto_apply=False)
    assert res["ok"] is True and res["changed"] is False
    assert "Nova versão disponível" in logs[0]
    assert (source_repo["work"] / "app.py").read_text(encoding="utf-8") == "VERSION = 1\n"

    logs.clear()
    res = updater.run_once(ui=ui, auto_apply=True)
    assert res["changed"] is True
    assert "Reinicie" in logs[0]
    assert (source_repo["work"] / "app.py").read_text(encoding="utf-8") == "VERSION = 2\n"


def test_plugin_points_to_this_fork_and_reports_status(source_repo, monkeypatch):
    assert updater.REPO == "lucbruna/Jarvis-Mark-LVI-Atualizado"
    assert updater_plugin.updater is updater
    src = (ROOT / "plugins" / "updater.py").read_text(encoding="utf-8")
    assert "FatihMakes/Mark-LVI" not in src
    assert "status=done" in updater_plugin.run({"action": "status"})
    monkeypatch.setattr(updater, "check_for_update", lambda *a, **kw: None)
    assert "status=failed" in updater_plugin.run({"action": "check"})  # offline



def test_release_asset_selection_ignores_installer_exe():
    assets = [
        {"name": "MarkLVI-Setup-1.0.1.exe", "browser_download_url": "installer"},
        {"name": "update-manifest.json", "browser_download_url": "manifest"},
        {"name": "Mark-LVI.exe", "browser_download_url": "app"},
    ]
    selected = updater._find_exe_asset(assets, {"exe_name": "Mark-LVI.exe"})
    assert selected == assets[2]


def test_release_asset_selection_uses_manifest_name_case_insensitively():
    assets = [
        {"name": "MarkLVI-Setup-1.0.1.exe"},
        {"name": "mark-lvi.exe"},
    ]
    assert updater._find_exe_asset(assets, {"exe_name": "Mark-LVI.exe"}) == assets[1]


def test_release_asset_selection_fails_closed_when_app_exe_missing():
    assets = [{"name": "MarkLVI-Setup-1.0.1.exe"}]
    assert updater._find_exe_asset(assets, {"exe_name": "Mark-LVI.exe"}) is None


def test_windows_replace_script_waits_for_exit_and_keeps_rollback(tmp_path):
    exe = tmp_path / "Mark-LVI.exe"
    staged = tmp_path / "Mark-LVI.exe.new"
    script = updater._windows_replace_script(exe, staged, 12345)

    assert 'tasklist /FI "PID eq %TARGET_PID%"' in script
    assert "goto wait_for_exit" in script
    assert 'Mark-LVI.exe.bak' in script
    assert "if errorlevel 1" in script
    assert 'start ""' in script


def test_request_ui_restart_uses_ui_event_loop():
    calls = []

    class Root:
        def after(self, delay, callback):
            calls.append(("after", delay))
            callback()

        def destroy(self):
            calls.append(("destroy",))

    ui = type("UI", (), {"root": Root()})()
    assert updater._request_ui_restart(ui) is True
    assert calls == [("after", 0), ("destroy",)]


def test_request_ui_restart_prefers_explicit_callback():
    calls = []
    ui = type("UI", (), {"root": None})()
    assert updater._request_ui_restart(ui, lambda: calls.append("restart")) is True
    assert calls == ["restart"]

def test_schedule_replace_rejects_unsafe_path(tmp_path):
    bad = tmp_path / 'bad"name.exe'
    with pytest.raises(ValueError):
        updater._schedule_replace(bad, b"data")



def test_safe_message_removes_sensitive_lines_and_keeps_diagnostic_context():
    message = (
        "Falha ao baixar atualização.\\n"
        "Authorization: Bearer abc123\\n"
        "token=secret-value\\n"
        "password=hunter2\\n"
        "api_key=private-key\\n"
        "Erro de conexão"
    )
    safe = updater._safe_message(message)
    assert "Falha ao baixar atualização." in safe
    assert "Erro de conexão" in safe
    for secret in ("abc123", "secret-value", "hunter2", "private-key"):
        assert secret not in safe


def test_safe_message_truncates_long_diagnostics():
    assert len(updater._safe_message("x" * 500)) == 300
