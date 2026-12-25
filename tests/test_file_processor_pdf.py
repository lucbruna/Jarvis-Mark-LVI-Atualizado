"""Regression tests for PDF fallback extraction edge cases."""
import sys
from types import SimpleNamespace

from actions import file_processor


def test_pdf_fallback_tolerates_pages_without_extractable_text(monkeypatch, tmp_path):
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"%PDF-fake")

    pages = [
        SimpleNamespace(extract_text=lambda: None),
        SimpleNamespace(extract_text=lambda: "Readable page"),
    ]
    fake_pdf = SimpleNamespace(PdfReader=lambda stream: SimpleNamespace(pages=pages))
    monkeypatch.setitem(sys.modules, "pdfplumber", None)
    monkeypatch.setitem(sys.modules, "PyPDF2", fake_pdf)

    result = file_processor._process_pdf(source, "extract_text", {})

    assert "Text extracted" in result
    assert (tmp_path / "sample_text.txt").read_text(encoding="utf-8") == "\nReadable page\n"
