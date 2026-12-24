import sys
from pathlib import Path

ANDROID_ROOT = Path(__file__).resolve().parents[1] / "android"
sys.path.insert(0, str(ANDROID_ROOT))

from jarvis_mobile.engine import MobileEngine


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
