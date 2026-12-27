from core.remote_command import build_remote_command_prompt


def test_remote_command_is_explicitly_routed_to_desktop_tools():
    prompt = build_remote_command_prompt(
        "  Abra o Chrome e maximize a janela  ",
        {"open_app", "window_control", "unrelated_tool"},
    )

    assert "[ANDROID REMOTE DESKTOP TASK]" in prompt
    assert "Abra o Chrome e maximize a janela" in prompt
    assert "open_app, window_control" in prompt
    assert "unrelated_tool" not in prompt
    assert "call the appropriate registered tool" in prompt
    assert "Respect every existing permission and confirmation gate" in prompt


def test_remote_command_preserves_unicode_and_does_not_invent_tools():
    prompt = build_remote_command_prompt(
        "Digite: ação, coração e informação",
        {"browser_control"},
    )

    assert "ação, coração e informação" in prompt
    assert "Desktop tools available on this PC: browser_control." in prompt
    assert "screen_agent for multi-step visual work" in prompt


def test_remote_command_rejects_empty_input():
    import pytest

    with pytest.raises(ValueError, match="cannot be empty"):
        build_remote_command_prompt("  ", {"open_app"})
