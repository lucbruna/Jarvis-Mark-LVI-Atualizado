"""Regression tests for launching VS Code without a shell wrapper."""
from actions import dev_agent


def test_open_vscode_uses_native_executable_without_shell(tmp_path, monkeypatch):
    executable = tmp_path / "code.exe"
    executable.write_text("fake executable", encoding="utf-8")
    executable.chmod(0o755)  # POSIX CI checks executable permissions before mocked Popen.
    calls = []

    monkeypatch.setattr(dev_agent.shutil, "which", lambda name: str(executable))
    monkeypatch.setattr(
        dev_agent.subprocess, "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)) or object(),
    )
    monkeypatch.setattr(dev_agent.time, "sleep", lambda *_: None)

    assert dev_agent._open_vscode(tmp_path) is True
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == str(executable)
    assert args[1] == str(tmp_path.resolve())
    assert kwargs["shell"] is False


def test_open_vscode_rejects_missing_directory(tmp_path):
    assert dev_agent._open_vscode(tmp_path / "does-not-exist") is False
