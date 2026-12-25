"""Regression tests for package manager exit-code handling."""
from types import SimpleNamespace

from plugins import package_install


def test_nonzero_exit_is_failure_even_when_output_looks_successful(monkeypatch):
    calls = []
    results = [
        SimpleNamespace(returncode=1, stdout="Package installed", stderr=""),
        SimpleNamespace(returncode=0, stdout="Installed by Chocolatey", stderr=""),
    ]

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return results.pop(0)

    monkeypatch.setattr(package_install.subprocess, "run", fake_run)

    result = package_install.run({"package": "git", "manager": "auto"})

    assert result.startswith("choco: Installed by Chocolatey")
    assert len(calls) == 2
    assert all(kwargs["shell"] is False for _, kwargs in calls)


def test_zero_exit_is_success_even_when_output_contains_warning(monkeypatch):
    monkeypatch.setattr(
        package_install.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0, stdout="Warning: optional feature skipped", stderr=""
        ),
    )

    result = package_install.run({"package": "Git.Git", "manager": "winget"})

    assert result.startswith("winget: Warning:")


def test_invalid_package_is_rejected_without_execution(monkeypatch):
    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("package manager must not run for invalid package")

    monkeypatch.setattr(package_install.subprocess, "run", unexpected_run)

    result = package_install.run({"package": "git & whoami", "manager": "winget"})

    assert result.startswith("Invalid package identifier")
