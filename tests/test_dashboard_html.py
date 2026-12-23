"""Regression checks for the lightweight holographic web dashboard."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "dashboard" / "static" / "app.html"


def _html():
    return HTML.read_text(encoding="utf-8")


def test_dashboard_keeps_the_existing_remote_control_contract():
    html = _html()
    required_ids = {
        "toast", "pill", "st", "enc", "connection-state", "crypto-state",
        "feed", "inp", "file-inp", "mic-btn", "wake",
    }
    ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', html))
    assert required_ids <= ids
    for marker in (
        "sessionStorage.getItem('jarvis_token')",
        "sessionStorage.getItem('jarvis_key')",
        "AES-GCM",
        "new WebSocket(_wsUrl)",
        "'/api/command'",
        "'/api/upload'",
        "'/ws/phone-audio",
        "function doWake()",
        "async function doMic()",
    ):
        assert marker in html


def test_holographic_core_uses_lightweight_css_3d_and_live_states():
    html = _html()
    for marker in (
        "Holographic Command Deck",
        'id="jarvis-core"',
        "backdrop-filter:",
        "perspective:",
        "transform-style:preserve-3d",
        "core.classList.toggle('is-active', s === 'active')",
        "core.classList.add('is-thinking')",
        "@media(prefers-reduced-motion:reduce)",
    ):
        assert marker in html


def test_dashboard_does_not_require_a_remote_3d_runtime():
    html = _html()
    assert not re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE)
    assert "three.min.js" not in html.lower()
    assert "webgl" not in html.lower()
