import sys
from pathlib import Path

ANDROID_ROOT = Path(__file__).resolve().parents[1] / "android"
sys.path.insert(0, str(ANDROID_ROOT))

from jarvis_mobile.engine import MobileEngine
from jarvis_mobile.voice import AndroidVoice


def test_android_voice_maps_recognition_errors_to_actionable_messages():
    assert AndroidVoice._speech_error(6) == "NENHUMA FALA DETECTADA"
    assert AndroidVoice._speech_error(7) == "NÃO ENTENDI. TENTE NOVAMENTE."
    assert AndroidVoice._speech_error(9) == "PERMISSÃO DE MICROFONE NEGADA"
    assert " (42)" in AndroidVoice._speech_error(42)


def test_android_voice_close_is_safe_without_android_runtime():
    voice = AndroidVoice(lambda _text: None, lambda _status: None)
    voice.close()
    assert voice._closed is True
    assert voice._listening is False
    assert voice._pending_speech is None


def test_mobile_engine_saves_lists_and_completes_tasks(tmp_path):
    engine = MobileEngine(tmp_path)
    saved = engine.handle("anotar comprar pilhas")
    assert "Tarefa salva" in saved.message

    listed = engine.handle("listar tarefas")
    assert "1: comprar pilhas" in listed.message

    completed = engine.handle("concluir tarefa 1")
    assert "concluída" in completed.message

    assert "não tem tarefas pendentes" in engine.handle("listar tarefas").message


def test_mobile_engine_handles_date_time_and_unknown_commands(tmp_path):
    engine = MobileEngine(tmp_path)
    assert "Hoje é" in engine.handle("que dia é hoje").message
    assert "Agora são" in engine.handle("que horas são").message
    assert "só está disponível no Android" in engine.handle("abra o navegador").message


def test_mobile_memory_persists_between_engine_instances(tmp_path):
    first = MobileEngine(tmp_path)
    saved = first.handle("lembre que minha cor favorita é azul")
    assert "Guardei" in saved.message

    second = MobileEngine(tmp_path)
    recalled = second.handle("o que você lembra")
    assert "minha cor favorita é azul" in recalled.message


def test_mobile_memory_can_search_saved_notes(tmp_path):
    engine = MobileEngine(tmp_path)
    engine.handle("lembre que o código do projeto é Jarvis")
    engine.handle("lembre que preciso comprar café")

    found = engine.handle("buscar na memória projeto")
    assert "código do projeto é Jarvis" in found.message
    assert "comprar café" not in found.message

    missing = engine.handle("buscar na memória viagem")
    assert "Não encontrei" in missing.message


def test_mobile_reminders_are_persisted_listed_and_cancelled(tmp_path):
    first = MobileEngine(tmp_path)
    created = first.handle("lembrete 2099-05-10 09:30 renovar documento")
    assert "Lembrete 1 salvo" in created.message
    assert "notificação Android" in created.message

    second = MobileEngine(tmp_path)
    listed = second.handle("listar lembretes")
    assert "renovar documento" in listed.message
    assert "10/05/2099 09:30" in listed.message

    cancelled = second.handle("cancelar lembrete 1")
    assert "cancelado" in cancelled.message
    assert "não tem lembretes ativos" in second.handle("listar lembretes").message


def test_mobile_rejects_past_or_invalid_reminder_dates(tmp_path):
    engine = MobileEngine(tmp_path)
    past = engine.handle("lembrete 2000-01-01 09:00 ligar para alguém")
    invalid = engine.handle("lembrete 2099-02-30 09:00 data impossível")
    assert "precisa estar no futuro" in past.message
    assert "Data inválida" in invalid.message
    assert "não tem lembretes ativos" in engine.handle("listar lembretes").message


def test_mobile_reminder_accepts_create_and_delete_aliases(tmp_path):
    engine = MobileEngine(tmp_path)
    created = engine.handle("criar lembrete 2099-08-15 14:45 consultar agenda")
    assert "Lembrete 1 salvo" in created.message

    deleted = engine.handle("excluir lembrete 1")
    assert "cancelado" in deleted.message
    assert "não tem lembretes ativos" in engine.handle("listar lembretes").message


def test_mobile_engine_exposes_active_and_cancelled_reminders_for_android_sync(tmp_path):
    engine = MobileEngine(tmp_path)
    engine.handle("lembrete 2099-09-20 08:00 consulta")
    engine.handle("lembrete 2099-09-21 08:00 exame")
    engine.handle("cancelar lembrete 2")

    reminders = engine.all_reminders()
    assert len(reminders) == 2
    assert reminders[0]["dismissed"] == 0
    assert reminders[1]["dismissed"] == 1
    assert reminders[0]["message"] == "consulta"

from io import BytesIO
from urllib.error import HTTPError

import pytest

from jarvis_mobile.online import OnlineAssistant, OnlineAssistantError


def test_online_assistant_requires_https_model_and_key():
    with pytest.raises(OnlineAssistantError, match="HTTPS"):
        OnlineAssistant("http://example.com/chat", "model", "secret")
    with pytest.raises(OnlineAssistantError, match="modelo"):
        OnlineAssistant("https://example.com/chat", "", "secret")
    with pytest.raises(OnlineAssistantError, match="chave"):
        OnlineAssistant("https://example.com/chat", "model", "")


def test_online_assistant_sends_compatible_request_and_returns_answer(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _limit):
            return '{"choices":[{"message":{"content":"Olá! Como posso ajudar?"}}]}'.encode("utf-8")

    def fake_urlopen(request, timeout, context=None):
        captured["url"] = request.full_url
        captured["headers"] = request.headers
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return Response()

    import json
    import jarvis_mobile.online as online_module
    monkeypatch.setattr(online_module, "urlopen", fake_urlopen)

    assistant = OnlineAssistant("https://example.com/v1/chat/completions", "test-model", "do-not-log")
    answer = assistant.ask("  Oi   Jarvis ", [{"role": "assistant", "content": "Olá."}])

    assert answer == "Olá! Como posso ajudar?"
    assert captured["url"].startswith("https://")
    assert captured["headers"]["Authorization"] == "Bearer do-not-log"
    assert captured["body"]["model"] == "test-model"
    assert captured["body"]["messages"][-1] == {"role": "user", "content": "Oi Jarvis"}
    assert captured["timeout"] >= 5


def test_online_assistant_sanitizes_authentication_and_rate_limit_errors(monkeypatch):
    import jarvis_mobile.online as online_module

    def unauthorized(_request, timeout, context=None):
        raise HTTPError("https://example.com", 401, "unauthorized", {}, None)

    monkeypatch.setattr(online_module, "urlopen", unauthorized)
    assistant = OnlineAssistant("https://example.com/chat", "model", "secret")
    with pytest.raises(OnlineAssistantError, match="chave de API"):
        assistant.ask("teste")


def test_online_assistant_rejects_oversized_prompt():
    assistant = OnlineAssistant("https://example.com/chat", "model", "secret")
    with pytest.raises(OnlineAssistantError, match="muito longa"):
        assistant.ask("x" * (OnlineAssistant.MAX_MESSAGE_CHARS + 1))



def test_android_device_actions_only_allowlisted_app_names():
    from jarvis_mobile.device_actions import AndroidDeviceActions

    class FakeAndroid:
        def __init__(self):
            self.launched = []
        def launch_app(self, aliases):
            self.launched.append(aliases)
            return True

    adapter = FakeAndroid()
    actions = AndroidDeviceActions(android=adapter)
    assert actions.handle("abrir WhatsApp") == "Abri whatsapp."
    assert adapter.launched == [("whatsapp",)]
    assert actions.handle("abrir aplicativo desconhecido") is None
    assert actions.handle("abrir navegador") == "Abri navegador."
    assert actions.handle("abra o navegador") == "Abri navegador."
    assert actions.handle("abrir câmera") == "Abri câmera."


def test_android_device_actions_opens_only_supported_settings():
    from jarvis_mobile.device_actions import AndroidDeviceActions

    class FakeAndroid:
        def __init__(self):
            self.opened = []
        def open_settings(self, target):
            self.opened.append(target)

    adapter = FakeAndroid()
    actions = AndroidDeviceActions(android=adapter)
    assert actions.handle("abrir configurações de wifi") == "Abri as configurações de wifi."
    assert adapter.opened == ["wifi"]
    assert actions.handle("abrir configurações de rede avançada") is None


def test_android_device_actions_reports_battery_level():
    from jarvis_mobile.device_actions import AndroidDeviceActions

    class FakeAndroid:
        def battery(self):
            return 75, 100

    actions = AndroidDeviceActions(android=FakeAndroid())
    assert actions.handle("porcentagem da bateria") == "A bateria está em 75 por cento."


def test_mobile_engine_routes_native_android_commands_through_device_action_layer(tmp_path):
    engine = MobileEngine(tmp_path)

    class FakeDeviceActions:
        def __init__(self):
            self.commands = []

        def handle(self, command):
            self.commands.append(command)
            if command.casefold() == "abrir navegador":
                return "Abri navegador."
            return None

    fake = FakeDeviceActions()
    engine.device_actions = fake

    result = engine.handle("abrir navegador")

    assert result.message == "Abri navegador."
    assert fake.commands == ["abrir navegador"]


def test_online_assistant_close_erases_session_key_and_blocks_new_requests():
    assistant = OnlineAssistant("https://example.com/chat", "model", "temporary-secret")

    assistant.close()

    assert assistant.api_key == ""
    with pytest.raises(OnlineAssistantError, match="sessão.*encerrada"):
        assistant.ask("teste")


def test_reminder_alarm_plan_schedules_future_and_cancels_dismissed_expired_or_invalid():
    from datetime import datetime, timedelta, timezone
    from jarvis_mobile.notifications import build_reminder_alarm_plan

    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    future = (now + timedelta(minutes=15)).isoformat()
    expired = (now - timedelta(minutes=1)).isoformat()
    schedules, cancellations = build_reminder_alarm_plan([
        {"id": 1, "message": "consulta", "due_at": future, "dismissed": 0},
        {"id": 2, "message": "cancelado", "due_at": future, "dismissed": 1},
        {"id": 3, "message": "antigo", "due_at": expired, "dismissed": 0},
        {"id": 4, "message": "inválido", "due_at": "data inválida", "dismissed": 0},
    ], now=now)

    assert schedules == [(1, int((now + timedelta(minutes=15)).timestamp() * 1000), "consulta")]
    assert cancellations == [2, 3, 4]


def test_reminder_alarm_plan_handles_empty_list():
    from datetime import datetime, timezone
    from jarvis_mobile.notifications import build_reminder_alarm_plan

    assert build_reminder_alarm_plan([], now=datetime(2030, 1, 1, tzinfo=timezone.utc)) == ([], [])


def test_desktop_link_requires_https_and_valid_pairing_pin():
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    with pytest.raises(DesktopLinkError, match="HTTPS"):
        DesktopLink("http://192.168.1.10:8000")
    link = DesktopLink("https://192.168.1.10:8001", opener=lambda *_a, **_k: None,
                       crypto=object())
    with pytest.raises(DesktopLinkError, match="8 caracteres"):
        link.pair("1234")


def test_desktop_link_pairs_and_sends_only_encrypted_commands():
    import json
    from jarvis_mobile.desktop_link import DesktopLink

    calls = []

    class Response:
        def __init__(self, payload):
            self.payload = payload
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def read(self, _limit):
            return json.dumps(self.payload).encode("utf-8")

    def opener(request, timeout):
        body = json.loads(request.data.decode("utf-8"))
        calls.append((request.full_url, dict(request.header_items()), body, timeout))
        if request.full_url.endswith("/login"):
            return Response({"ok": True, "token": "session-token"})
        return Response({"ok": True})

    class Crypto:
        def encrypt(self, key, message):
            assert key == "ABCDEFGH"
            assert message == "abrir navegador"
            return "ciphertext"

    link = DesktopLink("https://192.168.1.10:8001", opener=opener, crypto=Crypto())
    link.pair("abcdefgh")
    link.send_command("  abrir   navegador  ")

    assert calls[0][0].endswith("/login")
    assert calls[1][0].endswith("/api/command")
    assert calls[1][2] == {"enc": "ciphertext"}
    assert calls[1][1]["Authorization"] == "Bearer session-token"
    link.close()
    assert link.token == ""
    assert link.pairing_key == ""


def test_desktop_link_rejects_commands_without_session_or_over_limit():
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    link = DesktopLink("https://localhost:8001", opener=lambda *_a, **_k: None,
                       crypto=object())
    with pytest.raises(DesktopLinkError, match="Conecte"):
        link.send_command("status")
    link.token = "token"
    link.pairing_key = "ABCDEFGH"
    with pytest.raises(DesktopLinkError, match="longo"):
        link.send_command("x" * (link.MAX_COMMAND_CHARS + 1))


def test_android_voice_pause_releases_audio_but_keeps_adapter_reusable():
    class FakeRecognizer:
        def __init__(self):
            self.cancelled = 0
            self.destroyed = 0
        def cancel(self):
            self.cancelled += 1
        def destroy(self):
            self.destroyed += 1

    voice = AndroidVoice(lambda _text: None, lambda _status: None)
    recognizer = FakeRecognizer()
    voice._recognizer = recognizer
    voice._listener = object()
    voice._listening = True

    voice.pause()

    assert voice._paused is True
    assert voice._closed is False
    assert voice._listening is False
    assert recognizer.cancelled == 1
    assert recognizer.destroyed == 1
    assert voice._recognizer is None
    assert voice._listener is None

    voice.resume()
    assert voice._paused is False
    assert voice._closed is False


def test_android_voice_pause_is_idempotent_and_close_stays_final():
    voice = AndroidVoice(lambda _text: None, lambda _status: None)
    voice.pause()
    voice.pause()
    voice.resume()
    voice.close()
    voice.resume()
    assert voice._closed is True
    assert voice._paused is True


def test_mobile_tool_executor_only_runs_validated_android_actions(tmp_path):
    engine = MobileEngine(tmp_path)

    class FakeDeviceActions:
        def __init__(self):
            self.commands = []
        def handle(self, command):
            self.commands.append(command)
            return "Abri WhatsApp." if command == "abrir whatsapp" else None

    fake = FakeDeviceActions()
    engine.device_actions = fake

    assert engine.execute_tool("open_android_app", {"app": "WhatsApp"}) == "Abri WhatsApp."
    assert fake.commands == ["abrir whatsapp"]
    assert "recusada" in engine.execute_tool("open_android_app", {"app": "Terminal"}).casefold()
    assert "recusada" in engine.execute_tool("open_android_app", {"app": "WhatsApp", "package": "evil"}).casefold()

    saved = engine.execute_tool("create_task", {"description": "comprar leite"})
    assert "Tarefa salva" in saved
    assert "comprar leite" in engine.execute_tool("list_tasks", {})
    assert "não reconhecida" in engine.execute_tool("run_shell", {"command": "whoami"})


def test_online_assistant_executes_provider_tool_call_and_returns_final_answer(monkeypatch):
    import json
    import jarvis_mobile.online as online_module

    requests = []
    responses = [
        {"choices": [{"message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_battery_1",
                "type": "function",
                "function": {"name": "get_battery_level", "arguments": "{}"},
            }],
        }}]},
        {"choices": [{"message": {
            "role": "assistant",
            "content": "A bateria está em 75 por cento.",
        }}]},
    ]

    class Response:
        def __init__(self, payload):
            self.payload = payload
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return None
        def read(self, _limit):
            return json.dumps(self.payload).encode("utf-8")

    def fake_urlopen(request, timeout, context=None):
        requests.append(json.loads(request.data.decode("utf-8")))
        return Response(responses.pop(0))

    monkeypatch.setattr(online_module, "urlopen", fake_urlopen)
    executed = []
    def executor(name, arguments):
        executed.append((name, arguments))
        return "A bateria está em 75 por cento."

    assistant = OnlineAssistant("https://example.com/v1/chat/completions", "gemini-test", "temporary-key")
    answer = assistant.ask("Quanto tenho de bateria?", tool_executor=executor)

    assert answer == "A bateria está em 75 por cento."
    assert executed == [("get_battery_level", {})]
    assert requests[0]["tool_choice"] == "auto"
    assert any(item["role"] == "tool" and item["tool_call_id"] == "call_battery_1"
               for item in requests[1]["messages"])
