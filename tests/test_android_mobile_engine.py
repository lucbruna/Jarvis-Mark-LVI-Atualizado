import re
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


def test_android_voice_dispatches_speech_recognizer_to_android_main_thread():
    source = (ANDROID_ROOT / "jarvis_mobile" / "voice.py").read_text(encoding="utf-8")
    dispatch = source.index("activity.runOnUiThread(self._start_runnable)")
    recognizer = source.index("SpeechRecognizer.createSpeechRecognizer(activity)")
    assert "class StartRunnable(PythonJavaClass)" in source
    assert '__javainterfaces__ = ["java/lang/Runnable"]' in source
    assert "def _listen_on_android_ui_thread(self):" in source
    assert dispatch < recognizer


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


def test_mobile_engine_marks_unhandled_commands_unavailable(tmp_path):
    # Routing to the paired desktop keys off this flag, not the message text
    # (a mojibake prefix once made the text check never match on device).
    engine = MobileEngine(tmp_path)
    miss = engine.handle("abra o bloco de notas")
    assert miss.unavailable is True
    assert "não está disponível" in miss.message
    assert engine.handle("que horas são").unavailable is False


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

    def fake_urlopen(request, timeout):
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

    def unauthorized(_request, timeout):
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


def test_desktop_worker_does_not_rebind_outer_link():
    # Regression: assigning `link = self._restore_desktop_link()` inside the
    # send worker made `link` a worker-local, so the preceding
    # `if link is None` raised UnboundLocalError and every send died right
    # after "desktop worker begin" (breadcrumb log). The worker must use a
    # differently-named local (active_link) and only read the outer link.
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "android" / "main.py").read_text(encoding="utf-8")
    assert "active_link = link" in src
    # Negative lookbehind: `active_link = ...` legitimately contains the
    # substring; only a bare rebinding of `link` is the bug.
    assert not re.search(r"(?<!active_)link = self\._restore_desktop_link\(\)", src)


def test_desktop_pair_popup_shows_error_and_keeps_code_on_failure():
    # Regression: `pin.text = ""` ran before pairing and errors only went to
    # self._status() behind the modal popup, so a typo in the 8-char code or
    # TLS fingerprint silently wiped what the user typed and left the popup
    # looking frozen with no explanation.
    source = (ANDROID_ROOT / "main.py").read_text(encoding="utf-8")
    start = source.index("        def pair_pc(*_):")
    end = source.index("        connect.bind(on_release=pair_pc)", start)
    body = source[start:end]
    failure_branch = body.index("if error:")
    success_branch = body.index("self._save_desktop_state(link)")

    assert source.index("    def _open_desktop_settings(self):") < start
    assert 'error_lbl.text = ""' in body[:body.index("def worker():")]
    assert "error_lbl.text = error" in body[failure_branch:success_branch]
    assert 'pin.text = ""' not in body[:failure_branch]
    assert 'pin.text = ""' in body[success_branch:]

    popup = source[source.index("    def _open_desktop_settings(self):"):start]
    assert "password=False" in popup
    assert "multiline=True" in popup
    assert "error_lbl = Label(" in popup


def test_desktop_link_requires_valid_url_and_pairing_pin():
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    # HTTP is allowed because the dashboard supports plain HTTP on LAN;
    # HTTPS is also allowed (self-signed). Garbage schemes are rejected.
    DesktopLink("http://192.168.1.10:8000", opener=lambda *_a, **_k: None, crypto=object())
    with pytest.raises(DesktopLinkError, match="URL do PC"):
        DesktopLink("ftp://192.168.1.10:8000")
    link = DesktopLink("https://192.168.1.10:8001", opener=lambda *_a, **_k: None,
                       crypto=object())
    with pytest.raises(DesktopLinkError, match="8 caracteres"):
        link.pair("1234")


def test_desktop_link_pins_tls_even_from_plain_http_manual_url():
    """The PC shows IP:8000 for manual entry; with HTTPS on, POST /login is
    redirected to https://IP:8001. The fingerprint must pin that redirect too.
    """
    from jarvis_mobile.desktop_link import DesktopLink, _FingerprintHTTPSHandler

    fp = "a" * 64
    link = DesktopLink("http://192.168.1.10:8000", tls_fingerprint=fp)
    assert getattr(link.opener, "__self__", None) is not None
    handler = getattr(link.opener.__self__, "handlers", [])
    assert any(isinstance(h, _FingerprintHTTPSHandler) for h in handler)
    assert any(h._expected_fingerprint == fp for h in handler
               if isinstance(h, _FingerprintHTTPSHandler))


def test_desktop_link_https_pairing_with_pinned_fingerprint():
    """Regression: _FingerprintHTTPSHandler.https_open read a non-existent
    self._check_hostname, so EVERY HTTPS pairing died with AttributeError
    ("Falha inesperada ao conectar ao PC") while the browser QR login worked.
    """
    import datetime
    import hashlib
    import http.server
    import ipaddress
    import json
    import ssl
    import tempfile
    import threading
    from pathlib import Path
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "JARVIS")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]),
                critical=False)
            .sign(key, hashes.SHA256()))
    fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            ok = self.path == "/login" and json.loads(body).get("pin") == "AB2CD3EF"
            out = json.dumps({"ok": ok, "token": "session-token"} if ok
                             else {"ok": False}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as td:
        kp, cp = Path(td) / "k.pem", Path(td) / "c.pem"
        kp.write_bytes(key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()))
        cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        ctx.load_cert_chain(str(cp), str(kp))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            link = DesktopLink(f"https://127.0.0.1:{port}", tls_fingerprint=fp)
            link.pair("AB2CD3EF")
            assert link.token == "session-token"
            with pytest.raises(DesktopLinkError, match="não corresponde"):
                DesktopLink(f"https://127.0.0.1:{port}",
                            tls_fingerprint="0" * 64).pair("AB2CD3EF")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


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
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        calls.append((request.full_url, dict(request.header_items()), body, timeout, request.get_method()))
        if request.full_url.endswith("/login"):
            return Response({"ok": True, "token": "session-token"})
        if request.full_url.endswith("/api/command") and request.get_method() == "POST":
            return Response({"ok": True, "command_id": "a" * 32, "status": "queued"})
        if request.full_url.endswith("/api/command/" + "a" * 32):
            return Response({"command_id": "a" * 32, "status": "submitted"})
        return Response({"ok": True})

    class Crypto:
        def encrypt(self, key, message):
            assert key == "ABCDEFGH"
            assert message == "abrir navegador"
            return "ciphertext"

    link = DesktopLink("https://192.168.1.10:8001", opener=opener, crypto=Crypto())
    link.pair("abcdefgh")
    command_id = link.send_command("  abrir   navegador  ")
    status = link.get_command_status(command_id)

    assert command_id == "a" * 32
    assert status["status"] == "submitted"
    assert calls[0][0].endswith("/login")
    assert calls[1][0].endswith("/api/command")
    assert calls[1][2] == {"enc": "ciphertext"}
    assert calls[1][1]["Authorization"] == "Bearer session-token"
    assert calls[2][0].endswith("/api/command/" + "a" * 32)
    assert calls[2][4] == "GET"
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


def test_ai_tools_are_allowlisted_and_validated(tmp_path):
    from jarvis_mobile import tools

    class FakeAndroid:
        opened = []

        def abrir_app(self, app):
            self.opened.append(app)

    run = tools.Executor(MobileEngine(tmp_path), FakeAndroid()).executar_lote
    assert "recusada" in run([{"name": "shell", "args": {"cmd": "ls"}}])
    assert "recusada" in run([{"name": "abrir_app", "args": {"app": "terminal"}}])
    assert "recusada" in run([{"name": "criar_tarefa", "args": {"descricao": "x"}},
                              {"name": "rm", "args": {}}])
    assert FakeAndroid.opened == []
    run([{"name": "criar_tarefa", "args": {"descricao": "comprar leite"}}])
    listed = run([{"name": "listar_tarefas", "args": {}}])
    assert "comprar leite" in listed and isinstance(listed, tools.Privado)


def test_local_commands_only_match_allowlisted_phrases():
    from jarvis_mobile.tools import comando_local

    assert comando_local("Abra o YouTube.") == ("abrir_app", {"app": "youtube"})
    assert comando_local("abrir configurações de Wi-Fi") == ("abrir_configuracao", {"painel": "wifi"})
    assert comando_local("abrir spotify") is None
    assert comando_local("abrir whatsapp; rm -rf /") is None



def test_desktop_status_poll_recovers_from_transient_network_error(monkeypatch):
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    link = DesktopLink("http://127.0.0.1:8000", opener=lambda *_a, **_k: None)
    calls = []
    updates = []

    def status(_command_id):
        calls.append(1)
        if len(calls) == 1:
            raise DesktopLinkError("PC indisponivel. Verifique URL/rede.")
        return {"command_id": "a" * 32, "status": "completed", "response": "Pronto"}

    monkeypatch.setattr(link, "get_command_status", status)
    monkeypatch.setattr("jarvis_mobile.desktop_link.time.sleep", lambda _delay: None)

    result = link.wait_for_command("a" * 32, timeout=2.0, on_status=updates.append)

    assert result["status"] == "completed"
    assert len(calls) == 2
    assert updates[-1]["status"] == "completed"


def test_desktop_status_poll_reports_lost_link_without_resending_command(monkeypatch):
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    link = DesktopLink("http://127.0.0.1:8000", opener=lambda *_a, **_k: None)
    sends = []

    def status(_command_id):
        raise DesktopLinkError("PC indisponivel. Verifique URL/rede.")

    monkeypatch.setattr(link, "get_command_status", status)
    monkeypatch.setattr(link, "send_command", lambda _command: sends.append(_command))
    monkeypatch.setattr("jarvis_mobile.desktop_link.time.sleep", lambda _delay: None)

    result = link.wait_for_command("b" * 32, timeout=0.02)

    assert result["status"] == "connection_lost"
    assert "não foi reenviado" in result["message"]
    assert sends == []


def test_desktop_status_poll_does_not_retry_auth_or_permanent_errors(monkeypatch):
    from jarvis_mobile.desktop_link import DesktopLink, DesktopLinkError

    link = DesktopLink("http://127.0.0.1:8000", opener=lambda *_a, **_k: None)
    calls = []

    def status(_command_id):
        calls.append(1)
        raise DesktopLinkError("Pareamento recusado ou sessao expirada.")

    monkeypatch.setattr(link, "get_command_status", status)
    with pytest.raises(DesktopLinkError, match="Pareamento recusado"):
        link.wait_for_command("c" * 32, timeout=5.0)
    assert len(calls) == 1



def test_android_voice_distinguishes_no_match_from_no_speech_capture():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parent.parent
        / "android"
        / "jarvis_mobile"
        / "voice.py"
    ).read_text(encoding="utf-8")
    assert "owner._speech_started = True" in source
    assert "owner._speech_peak_rms = level" in source
    assert "OUVI SUA VOZ, MAS O RECONHECEDOR NÃO CONSEGUIU IDENTIFICAR" in source
    assert "NENHUMA FALA FOI DETECTADA PELO RECONHECEDOR" in source
    assert "speech onError=" in source
    assert "TRANScrever" not in source
    assert "TRANSCREVER" in source


def test_android_manifest_declares_speech_recognition_queries():
    import xml.etree.ElementTree as ET

    spec = (ANDROID_ROOT / "buildozer.spec").read_text(encoding="utf-8")
    assert "android.extra_manifest_xml = src/android/manifest_queries.xml" in spec
    assert "android.extra_manifest_application_xml = src/android/manifest_application.xml" in spec
    permission_line = next(
        (line for line in spec.splitlines() if line.startswith("android.permissions = ")),
        "",
    )
    assert "RECORD_AUDIO" in permission_line

    queries = ET.fromstring(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
        + (ANDROID_ROOT / "src/android/manifest_queries.xml").read_text(encoding="utf-8")
        + "</manifest>"
    )
    ns = {"android": "http://schemas.android.com/apk/res/android"}
    assert queries.find(
        "queries/intent/action[@android:name='android.speech.RecognitionService']", ns
    ) is not None
    assert queries.find(
        "queries/intent/action[@android:name='android.speech.action.RECOGNIZE_SPEECH']", ns
    ) is not None


def test_android_extras_restores_native_voice_activity_with_embedded_fallback():
    source = (ANDROID_ROOT / "jarvis_mobile" / "extras.py").read_text(encoding="utf-8")
    assert "_native_listen = _Voice.listen" in source
    assert "_Voice.listen = listen" in source
    assert "Intent(Speech.ACTION_RECOGNIZE_SPEECH)" in source
    assert "queryIntentActivities(intent, 0)" in source
    assert "android_activity.bind(on_activity_result=on_result)" in source
    assert "current.startActivityForResult(intent, _REQUEST)" in source
    assert "current.runOnUiThread(self._voice_runnable)" in source
    assert "return _native_listen(self)" in source


def test_android_voice_maps_all_recognizer_error_codes():
    assert "SERVIÇO" in AndroidVoice._speech_error(4)
    assert "CLIENTE" in AndroidVoice._speech_error(5)
    assert "SOLICITAÇÕES" in AndroidVoice._speech_error(10)
    assert "DESCONECTADO" in AndroidVoice._speech_error(11)
    assert "PT-BR" in AndroidVoice._speech_error(12)
    assert "MODELO" in AndroidVoice._speech_error(13)
    assert "SUPORTE" in AndroidVoice._speech_error(14)
    assert "DOWNLOAD" in AndroidVoice._speech_error(15)


def test_android_voice_release_uses_main_thread_and_clears_pending_start():
    source = (ANDROID_ROOT / "jarvis_mobile" / "voice.py").read_text(encoding="utf-8")
    assert "def _release_recognizer(self):" in source
    assert "activity.runOnUiThread(runnable)" in source
    assert "owner._start_runnable = None" in source

    voice = AndroidVoice(lambda _text: None, lambda _status: None)
    voice._start_pending = True
    voice._start_runnable = object()
    voice.pause()
    assert voice._start_pending is False
    assert voice._start_runnable is None

    voice.resume()
    voice._start_pending = True
    voice._start_runnable = object()
    voice.close()
    assert voice._start_pending is False
    assert voice._start_runnable is None
