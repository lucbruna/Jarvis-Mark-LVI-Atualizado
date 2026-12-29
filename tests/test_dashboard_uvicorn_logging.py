"""Regression tests for Dashboard Uvicorn startup logging configuration."""

from pathlib import Path


def test_dashboard_uvicorn_servers_do_not_apply_default_logging_dictconfig():
    source = (
        Path(__file__).resolve().parents[1] / "dashboard" / "server.py"
    ).read_text(encoding="utf-8")

    # Both the HTTPS/HTTP dashboard and its HTTP-to-HTTPS redirector must
    # bypass Uvicorn's default dictConfig formatter setup. In packaged
    # Windows environments that setup can raise while configuring "default",
    # preventing the listener from starting at all.
    assert source.count("log_config=None") == 2
