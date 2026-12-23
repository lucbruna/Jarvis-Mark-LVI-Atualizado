"""Regression tests for config/key paths in frozen one-file builds."""
import sys

from core import secure_config


def test_frozen_config_and_fernet_key_use_executable_directory(tmp_path, monkeypatch):
    executable = tmp_path / "Mark-LVI.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    expected = tmp_path
    assert secure_config._runtime_base_dir() == expected
