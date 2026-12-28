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


def test_tool_declarations_match_engine_capabilities():
    from core.remote_command import filter_tool_declarations

    declarations = [
        {"name": "open_app"},
        {"name": "screen_process"},
        {"name": "close_camera"},
        {"name": "system_status"},
    ]

    # Gemini Live retains its complete tool set.
    assert filter_tool_declarations(declarations, None) == declarations

    # A pipeline without vision retains desktop actions but loses vision tools.
    visible = filter_tool_declarations(
        declarations, {"tools": True, "vision": False}
    )
    assert [item["name"] for item in visible] == ["open_app", "system_status"]

    # A provider without function calling receives no declarations.
    assert filter_tool_declarations(
        declarations, {"tools": False, "vision": True}
    ) == []


def test_internal_tools_are_not_reported_as_windows_desktop_actions():
    from core.remote_command import DESKTOP_TOOL_NAMES

    assert "open_app" in DESKTOP_TOOL_NAMES
    assert "computer_control" in DESKTOP_TOOL_NAMES
    assert "save_memory" not in DESKTOP_TOOL_NAMES
    assert "system_status" in DESKTOP_TOOL_NAMES


def test_tool_result_classification_requires_explicit_verified_success():
    from types import SimpleNamespace
    from core.remote_command import classify_tool_result

    def response(value):
        return SimpleNamespace(response={"result": value})

    assert classify_tool_result(response("status=done action=open_app verified=true")) == "done"
    assert classify_tool_result(response("status=failed action=open_app reason=missing")) == "failed"
    assert classify_tool_result(response("status=unverified action=window_control")) == "unverified"
    assert classify_tool_result(response("status=ask action=window_control")) == "unverified"
    assert classify_tool_result(response("Tool 'open_app' failed: not installed")) == "failed"
    assert classify_tool_result(response("Opened Notepad.")) == "unverified"
    assert classify_tool_result(response("Done.")) == "unverified"
