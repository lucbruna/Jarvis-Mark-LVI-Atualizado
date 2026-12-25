from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_security_monitor_overlay_close_and_reopen_contract():
    source = (ROOT / "ui.py").read_text(encoding="utf-8", errors="replace")
    start = source.index("class ResidentialVisionOverlay(_HudOverlay)")
    end = source.index("\ndef rv_safe(", start)
    overlay = source[start:end]

    assert 'QPushButton("✕  FECHAR")' in overlay
    assert "self._close_btn.clicked.connect(self.hide)" in overlay
    assert "if e.key() == Qt.Key.Key_Escape:" in overlay
    assert "self.hide()" in overlay

    open_start = source.index("    def _open_residential_vision(self):")
    open_end = source.index("\n    def _on_security_event", open_start)
    opener = source[open_start:open_end]
    assert 'getattr(self, "_residential_overlay", None)' in opener
    assert "if ov.isVisible():" in opener
    assert "self._centre_overlay(ov)" in opener
