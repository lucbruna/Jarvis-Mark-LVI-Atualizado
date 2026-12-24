"""Regression tests for Linux firewall detection and cloud CLI invocation."""
import importlib
import subprocess

import pytest

from dashboard.server import _ensure_linux_port_access


class FakeSubprocess:
    TimeoutExpired = subprocess.TimeoutExpired

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append((args, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_ufw_inactive_is_not_mistaken_for_active():
    fake = FakeSubprocess([
        subprocess.CompletedProcess(["ufw", "status"], 0, "Status: inactive\n", ""),
        subprocess.CompletedProcess(["firewall-cmd", "--state"], 1, "", ""),
        subprocess.CompletedProcess(["iptables", "-L"], 1, "", ""),
    ])
    privileged_calls = []

    _ensure_linux_port_access(8001, fake, lambda args: privileged_calls.append(args) or True)

    assert not any(args[:2] == ["ufw", "allow"] for args in privileged_calls)
    assert fake.calls[0][0] == ["ufw", "status"]


def test_ufw_active_opens_the_requested_port():
    fake = FakeSubprocess([
        subprocess.CompletedProcess(["ufw", "status"], 0, "Status: active\n", ""),
    ])
    privileged_calls = []

    _ensure_linux_port_access(8001, fake, lambda args: privileged_calls.append(args) or True)

    assert privileged_calls == [["ufw", "allow", "8001/tcp"]]
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("module_name", "binary", "plugin_name"),
    [
        ("plugins.aws_cli", "aws", "aws_cli"),
        ("plugins.azure_cli", "az", "azure_cli"),
    ],
)
def test_cloud_cli_uses_argv_without_shell(monkeypatch, module_name, binary, plugin_name):
    plugin = importlib.import_module(module_name)
    seen = {}
    monkeypatch.setattr(plugin.shutil, "which", lambda name: f"/usr/bin/{binary}")

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(plugin.subprocess, "run", fake_run)

    assert plugin.run({"command": "s3 ls; rm -rf x"}) == "ok"
    assert seen["args"] == [f"/usr/bin/{binary}", "s3", "ls;", "rm", "-rf", "x"]
    assert seen["kwargs"]["shell"] is False


@pytest.mark.parametrize(
    ("module_name", "binary"),
    [("plugins.aws_cli", "aws"), ("plugins.azure_cli", "az")],
)
def test_cloud_cli_reports_missing_executable(monkeypatch, module_name, binary):
    plugin = importlib.import_module(module_name)
    monkeypatch.setattr(plugin.shutil, "which", lambda name: None)

    assert "CLI not found" in plugin.run({"command": "version"})


@pytest.mark.parametrize(
    ("module_name", "binary"),
    [("plugins.aws_cli", "aws"), ("plugins.azure_cli", "az")],
)
def test_windows_batch_launcher_rejects_shell_metacharacters(monkeypatch, module_name, binary):
    from types import SimpleNamespace

    plugin = importlib.import_module(module_name)
    monkeypatch.setattr(plugin, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(plugin.shutil, "which", lambda name: rf"C:\\Tools\\{binary}.cmd")

    def unexpected_run(*args, **kwargs):
        raise AssertionError("batch launcher must reject shell syntax before execution")

    monkeypatch.setattr(plugin.subprocess, "run", unexpected_run)
    result = plugin.run({"command": "list && del important.txt"})
    assert result == "Command rejected: shell metacharacters are not allowed."
