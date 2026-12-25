"""Regression coverage for the outstanding PR #17 fixes."""
import ast
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_camera_button_style_is_defined_at_use_site():
    source = (ROOT / "ui.py").read_text(encoding="utf-8")
    start = source.index("class ResidentialVisionOverlay")
    end = source.index("class MemoryOverlay", start)
    camera = source[start:end]
    assert "b.setStyleSheet(f\"\"\"" in camera
    assert "b.setStyleSheet(_BTN_STYLE_DIM)" not in camera


def test_jira_urllib_parse_is_module_import_not_function_local():
    source = (ROOT / "plugins" / "jira_adv.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert any(isinstance(n, ast.Import) and any(a.name == "urllib.parse" for a in n.names)
               for n in tree.body)
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run")
    assert not any(isinstance(n, ast.Import) and any(a.name == "urllib.parse" for a in n.names)
                   for n in ast.walk(run))


def test_url_shortener_urllib_parse_is_module_import_not_function_local():
    source = (ROOT / "plugins" / "url_shortener.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert any(isinstance(n, ast.Import) and any(a.name == "urllib.parse" for a in n.names)
               for n in tree.body)
    run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run")
    assert not any(isinstance(n, ast.Import) and any(a.name == "urllib.parse" for a in n.names)
                   for n in ast.walk(run))


def test_database_schema_lookup_uses_bound_postgres_parameter():
    source = (ROOT / "plugins" / "database.py").read_text(encoding="utf-8")
    assert "WHERE table_name=:table_name" in source
    assert '{"table_name": table}' in source


def test_sqlite_schema_identifier_is_quoted_and_cannot_inject_statements(tmp_path, monkeypatch):
    from plugins import database
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)

    db = tmp_path / "schema-test.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE victim (id INTEGER)")
    conn.commit()
    conn.close()

    payload = {'action': 'schema', 'db_path': str(db),
               'table': 'victim") ; DROP TABLE victim; --'}
    database.run(payload)

    check = sqlite3.connect(db)
    try:
        names = [row[0] for row in check.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
    finally:
        check.close()
    assert "victim" in names


def test_voice_send_wrapper_captures_the_current_session_sender():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "async def _send_and_arm(*a, _send=_orig_send, **kw):" in source
    assert "result = await _send(*a, **kw)" in source


def test_ultra_hud_paints_clock_and_cached_cpu_ram_metrics():
    source = (ROOT / "core" / "ultra_hud.py").read_text(encoding="utf-8")
    assert 'self._system_metrics = {"cpu": None, "ram": None' in source
    assert "def _refresh_system_metrics(self, now=None):" in source
    assert "if now - self._metrics_sampled_at >= 1.5:" in source
    assert 'strftime("%H:%M:%S  ·  %d/%m/%Y")' in source
    assert 'cpu_text = f"CPU  {cpu:.0f}%"' in source
    assert 'ram_text = (f"RAM  {ram:.0f}%' in source
    paint = source[source.index("    def _paint_canvas(self, event):"):]
    assert "Live HUD strip" in paint
    assert "psutil.cpu_percent" not in paint
