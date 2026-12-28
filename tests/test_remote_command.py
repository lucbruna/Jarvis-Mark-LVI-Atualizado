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
    assert "open_app launches an application" in prompt
    assert "window_control manages named application windows" in prompt
    assert "Respect every existing permission and confirmation gate" in prompt


def test_remote_command_preserves_unicode_and_does_not_invent_tools():
    prompt = build_remote_command_prompt(
        "Digite: ação, coração e informação",
        {"browser_control"},
    )

    assert "ação, coração e informação" in prompt
    assert "Desktop tools available on this PC: browser_control." in prompt
    assert "browser_control performs work inside a browser" in prompt
    assert "screen_agent" not in prompt
    assert "file_controller" not in prompt


def test_remote_command_with_no_desktop_tools_does_not_suggest_missing_actions():
    prompt = build_remote_command_prompt("Abra o navegador", {"unrelated_tool"})

    assert "none of the standard desktop tools" in prompt
    assert "No standard desktop operation tool is available" in prompt
    assert "screen_agent" not in prompt
    assert "computer_control" not in prompt


def test_remote_command_rejects_empty_input():
    import pytest

    with pytest.raises(ValueError, match="cannot be empty"):
        build_remote_command_prompt("  ", {"open_app"})
