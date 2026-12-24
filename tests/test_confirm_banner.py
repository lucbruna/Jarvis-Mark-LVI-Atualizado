"""Regression test: confirmation details are displayed as literal, scrollable text."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPlainTextEdit

from ui import ConfirmBanner


def test_confirm_banner_preserves_complete_plain_text():
    app = QApplication.instance() or QApplication([])
    detail = "PowerShell: " + ("x" * 3900) + "\n<b>literal, not HTML</b>"
    banner = ConfirmBanner("Review command", detail)
    banner.show()
    app.processEvents()
    editor = banner.findChild(QPlainTextEdit)
    assert editor is not None
    assert editor.isReadOnly()
    assert editor.toPlainText() == detail
    assert editor.verticalScrollBar().maximum() > 0
    banner.close()
    app.processEvents()
