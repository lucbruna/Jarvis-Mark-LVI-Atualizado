"""Regression tests for resources required by packaged Windows builds."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_nuitka_onefile_includes_dashboard_static_assets():
    build_script = (ROOT / "scripts" / "build_nuitka.py").read_text(encoding="utf-8")
    assert '"--include-data-dir=dashboard/static=dashboard/static"' in build_script


def test_dashboard_static_pages_exist_for_packaging():
    static_dir = ROOT / "dashboard" / "static"
    assert (static_dir / "login.html").is_file()
    assert (static_dir / "app.html").is_file()
