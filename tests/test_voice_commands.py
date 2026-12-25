"""Regression tests for safe custom voice phrase matching."""
import json

from plugins import voice_commands as vc


def test_voice_phrase_normalization_handles_accents_and_punctuation():
    assert vc._normalize_phrase("  Abrir o YouTube! ") == "abrir o youtube"
    assert vc._normalize_phrase("AÇÃO, próxima") == "acao proxima"


def test_voice_match_uses_word_boundaries_and_longest_phrase():
    commands = {
        "abrir": "open_app",
        "abrir youtube": "youtube_video",
    }
    assert vc._match_command("Por favor, abrir YouTube agora", commands) == (
        "abrir youtube", "youtube_video"
    )
    assert vc._match_command("reabrir youtube", commands) is None


def test_voice_match_reports_ambiguous_equal_length_phrases():
    assert vc._match_command(
        "abrir agora",
        {"abrir": "open_app", "agora": "system_status"},
    ) == ("", "")


def test_voice_command_add_requires_tool_identifier_and_match_is_not_execution(
        monkeypatch, tmp_path):
    monkeypatch.setattr(vc, "_STORE", tmp_path / "voice_commands.json")
    bad = vc.run({"action": "add", "phrase": "abrir", "command": "Remove-Item C:\\*"})
    assert "status=failed" in bad
    numeric = vc.run({"action": "add", "phrase": "abrir", "command": "123invalid"})
    assert "status=failed" in numeric

    added = vc.run({"action": "add", "phrase": "Abrir YouTube!", "command": "youtube_video"})
    assert "status=done" in added
    stored = json.loads((tmp_path / "voice_commands.json").read_text(encoding="utf-8"))
    assert stored["commands"] == {"abrir youtube": "youtube_video"}

    matched = vc.run({"action": "match", "phrase": "Pode abrir YouTube agora"})
    assert "status=done" in matched
    assert "tool=youtube_video" in matched
    assert "execute_next=" in matched
    # Matching only returns the registered tool identifier; no command is run here.


def test_voice_match_does_not_trigger_negated_commands():
    commands = {"abrir youtube": "youtube_video"}
    assert vc._match_command("não abrir youtube", commands) is None
    assert vc._match_command("não quero abrir youtube", commands) is None
    assert vc._match_command("do not open youtube", {"open youtube": "youtube_video"}) is None
    assert vc._match_command("never open youtube", {"open youtube": "youtube_video"}) is None


def test_voice_match_still_accepts_positive_commands_after_normalization():
    commands = {"abrir youtube": "youtube_video"}
    assert vc._match_command("por favor, abrir youtube agora", commands) == (
        "abrir youtube", "youtube_video"
    )
