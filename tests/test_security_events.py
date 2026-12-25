from pathlib import Path

from core.security_events import SecurityAnnouncementGate


def test_voice_announcement_is_suppressed_during_cooldown():
    gate = SecurityAnnouncementGate(cooldown_seconds=20)
    message = "ALERTA: Portão — motion."
    assert gate.should_announce(message, now=100.0)
    assert not gate.should_announce(message, now=105.0)
    assert gate.should_announce(message, now=120.0)


def test_voice_gate_normalizes_whitespace_and_case():
    gate = SecurityAnnouncementGate(cooldown_seconds=15)
    assert gate.should_announce("ALERTA: Portão — motion", now=10.0)
    assert not gate.should_announce("  alerta: PORTÃO — MOTION  ", now=12.0)


def test_different_camera_or_event_keeps_independent_voice_slot():
    gate = SecurityAnnouncementGate(cooldown_seconds=20)
    assert gate.should_announce("ALERTA: Portão — motion", now=50.0)
    assert gate.should_announce("ALERTA: Garagem — motion", now=51.0)
    assert gate.should_announce("ALERTA: Portão — person", now=52.0)


def test_empty_announcement_is_never_spoken():
    gate = SecurityAnnouncementGate()
    assert not gate.should_announce("  ", now=1.0)


def test_gate_bounds_memory_when_many_unique_events_arrive():
    gate = SecurityAnnouncementGate(cooldown_seconds=10, max_entries=8)
    for index in range(20):
        assert gate.should_announce(f"camera-{index} motion", now=100.0 + index)
    assert len(gate._last_announced) <= 8


def test_main_rate_limits_only_voice_and_keeps_visual_event_logging():
    root = Path(__file__).resolve().parents[1]
    source = (root / "main.py").read_text(encoding="utf-8", errors="replace")
    assert "SecurityAnnouncementGate(cooldown_seconds=20.0)" in source
    handler = source[source.index("    def _on_security_event("):source.index("    def plugin_say(")]
    assert 'self.ui.write_log(f"SEC: {message}")' in handler
    assert "gate.should_announce(message)" in handler
    assert handler.index('self.ui.write_log(f"SEC: {message}")') < handler.index("gate.should_announce(message)")
    assert "self.plugin_say(" in handler
