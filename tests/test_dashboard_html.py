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
        "/ws/phone-audio",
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


def test_frozen_dashboard_reads_installed_static_fallback(tmp_path, monkeypatch):
    import sys
    import dashboard.server as server

    install = tmp_path / "install"
    asset = install / "dashboard" / "static" / "login.html"
    asset.parent.mkdir(parents=True)
    asset.write_text("<html>login</html>", encoding="utf-8")
    monkeypatch.setattr(server, "STATIC_DIR", tmp_path / "missing-extracted-static")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install / "Mark-LVI.exe"))
    assert server._read("login.html") == "<html>login</html>"


def test_installer_ships_dashboard_static_fallback():
    installer = (ROOT / "installer" / "marklvi.iss").read_text(encoding="utf-8")
    assert r'dashboard\static\*' in installer
    assert r'{app}\dashboard\static' in installer

def test_dashboard_renders_live_voice_and_thinking_states():
    html = _html()
    for marker in (
        "m.type === 'voice_state'",
        "function setVoiceState(state)",
        "core.classList.toggle('is-speaking'",
        "core.classList.toggle('is-listening'",
        "core.classList.toggle('is-thinking'",
        ".core-orb.is-speaking",
        ".core-orb.is-listening",
    ):
        assert marker in html


def test_mobile_keeps_a_compact_live_holographic_core_visible():
    html = _html()
    assert "Mobile core: keep the hologram present" in html
    assert re.search(r"@media\(max-width:760px\)\{[^}]*\.workspace\{[^}]*display:grid", html)
    assert re.search(r"@media\(max-width:760px\)\{(?:[^{}]*\{[^{}]*\})*?\s*\.side-shell\{[^}]*display:grid", html)
    assert ".side-shell .status-card,.side-shell .side-foot{display:none}" in html
    assert "grid-template-rows:94px minmax(0,1fr)" in html


def test_remote_avatar_uses_only_normalized_viseme_telemetry():
    html = _html()
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    for marker in (
        'm.type === \'mouth_motion\'',
        'id="jarvis-mouth"',
        "function setMouthMotion(message)",
        "mouth.style.transform",
        ".core-mouth",
    ):
        assert marker in html
    assert "def _publish_dashboard_mouth(" in main
    assert '"type": "mouth_motion"' in main
    assert "sum(f[1] for f in frames) / len(frames)" in main
    assert "self._publish_dashboard_mouth(" in main
