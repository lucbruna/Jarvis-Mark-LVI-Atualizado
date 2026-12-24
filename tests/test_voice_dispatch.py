from core.voice_dispatch import execute_custom_voice_command


class FakeRegistry:
    def __init__(self, tools):
        self.tools = tools
        self.calls = []

    def has(self, name):
        return name in self.tools

    def run(self, name, arguments, *args, **kwargs):
        self.calls.append((name, arguments, args, kwargs))
        return f"status=done action={name} verified=true"


def test_custom_voice_dispatch_executes_only_registered_action(monkeypatch):
    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("abrir navegador", "open_browser"),
    )
    actions = FakeRegistry({"open_browser"})
    plugins = FakeRegistry({})
    target, result = execute_custom_voice_command(
        "abrir navegador", {"url": "https://example.com"},
        actions, plugins, player="ui", speak="speak",
    )
    assert target == "open_browser"
    assert "status=done" in result
    assert actions.calls[0][0:2] == ("open_browser", {"url": "https://example.com"})
    assert actions.calls[0][2][0]["player"] == "ui"


def test_custom_voice_dispatch_uses_registered_plugin(monkeypatch):
    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("mostrar status", "system_status_plugin"),
    )
    actions = FakeRegistry({})
    plugins = FakeRegistry({"system_status_plugin"})
    target, result = execute_custom_voice_command(
        "mostrar status", {}, actions, plugins, player="ui",
    )
    assert target == "system_status_plugin"
    assert "status=done" in result
    assert plugins.calls[0][0:2] == ("system_status_plugin", {})


def test_custom_voice_dispatch_rejects_unknown_or_recursive_tools(monkeypatch):
    actions = FakeRegistry({})
    plugins = FakeRegistry({})
    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("abrir terminal", "powershell_arbitrary"),
    )
    target, result = execute_custom_voice_command(
        "abrir terminal", {}, actions, plugins,
    )
    assert target == "powershell_arbitrary"
    assert "status=failed" in result
    assert not actions.calls and not plugins.calls

    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("atalho", "voice_commands"),
    )
    target, result = execute_custom_voice_command("atalho", {}, actions, plugins)
    assert target == "voice_commands"
    assert "status=failed" in result


def test_custom_voice_dispatch_asks_when_phrase_is_ambiguous(monkeypatch):
    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("", ""),
    )
    target, result = execute_custom_voice_command(
        "frase ambigua", {}, FakeRegistry({}), FakeRegistry({}),
    )
    assert target == "voice_commands"
    assert "status=ask" in result

def test_custom_voice_dispatch_rejects_invalid_json_arguments(monkeypatch):
    monkeypatch.setattr(
        "core.voice_dispatch.resolve_command",
        lambda phrase: ("abrir navegador", "open_browser"),
    )
    actions = FakeRegistry({"open_browser"})
    plugins = FakeRegistry({})
    target, result = execute_custom_voice_command(
        "abrir navegador", "{not-json", actions, plugins,
    )
    assert target == "open_browser"
    assert "status=failed" in result
    assert not actions.calls
