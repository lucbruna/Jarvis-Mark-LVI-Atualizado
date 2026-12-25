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
    assert "ainda não está disponível" in engine.handle("abra o navegador").message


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
