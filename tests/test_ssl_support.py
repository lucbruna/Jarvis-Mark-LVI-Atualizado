"""Regression tests for TLS setup in the packaged Gemini Live client."""
import ssl
from pathlib import Path
from unittest.mock import Mock

from core.ssl_support import build_genai_http_options


ROOT = Path(__file__).resolve().parents[1]


def test_genai_tls_uses_explicit_os_default_context(monkeypatch):
    context = object()
    create_context = Mock(return_value=context)
    monkeypatch.setattr(ssl, "create_default_context", create_context)

    options = build_genai_http_options("v1alpha")

    create_context.assert_called_once_with()
    assert options["api_version"] == "v1alpha"
    assert options["client_args"]["verify"] is context
    assert options["async_client_args"]["verify"] is context
    assert options["async_client_args"]["ssl"] is context


def test_genai_tls_rejects_empty_api_version():
    import pytest

    with pytest.raises(ValueError, match="api_version"):
        build_genai_http_options("")


def test_live_client_uses_tls_helper_before_google_client_creation():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    start = source.index("    async def _open_session(")
    end = source.index("    async def run(", start)
    body = source[start:end]
    assert "http_options=build_genai_http_options(" in body
    assert "client = genai.Client(" in body
