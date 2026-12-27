"""Item 3: the risk table and the action diary, alone and wired into the gate."""

import json
import threading
from pathlib import Path

import pytest

from core import confirm, journal, paths, risk


# ── the risk table ────────────────────────────────────────────────────────────

def test_irreversible_always_asks():
    assert risk.always_asks("shutdown")
    assert risk.always_asks("delete_files")
    assert risk.always_asks("send_message")
    assert not risk.always_asks("close_others")


def test_unknown_key_is_safe():
    assert risk.level_of("something_new") == risk.SAFE
    assert not risk.needs_gate("something_new", risk.PC)
    assert risk.classify("something_new") == {}


def test_phone_asks_more_than_pc():
    assert not risk.needs_gate("close_others", risk.PC)
    assert risk.needs_gate("close_others", risk.PHONE)
    assert risk.needs_gate("shutdown", risk.PC)
    assert risk.needs_gate("shutdown", risk.PHONE)


def test_classify_reads_a_sentence():
    assert risk.classify("Apagar todos os arquivos")["level"] == risk.IRREVERSIBLE
    assert risk.classify("run code")["level"] == risk.SENSITIVE


def test_phone_chain_stops():
    risk.begin_turn(risk.PHONE)
    assert risk.note_step() and risk.note_step()
    assert not risk.note_step()
    assert risk.chain_count() == risk.MAX_PHONE_CHAIN
    risk.begin_turn(risk.PHONE)
    assert risk.chain_count() == 0


# ── the diary on disk ─────────────────────────────────────────────────────────

@pytest.fixture()
def diary(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.setattr(journal, "journal_file", lambda: tmp_path / "logs" / "actions.jsonl")
    return tmp_path / "logs" / "actions.jsonl"


def test_journal_round_trip(diary):
    journal.write("ask", tool="shutdown", title="Desligar", origin="pc", forced=True)
    journal.write("accepted", tool="shutdown", result="x" * 500)
    events = journal.recent()
    assert [e["event"] for e in events] == ["ask", "accepted"]
    assert events[0]["forced"] is True
    assert len(events[1]["result"]) == journal.MAX_RESULT_CHARS
    assert journal.summary(24) == {"ask": 1, "accepted": 1}
    for line in diary.read_text(encoding="utf-8").splitlines():
        json.loads(line)


def test_journal_survives_a_broken_line(diary):
    diary.parent.mkdir(parents=True, exist_ok=True)
    diary.write_text("{not json}\n", encoding="utf-8")
    journal.write("ask", tool="x")
    assert [e["event"] for e in journal.recent()] == ["ask"]


def test_journal_missing_file_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "journal_file", lambda: tmp_path / "none.jsonl")
    assert journal.recent() == []
    assert journal.summary() == {}


# ── the gate writes to it ────────────────────────────────────────────────────

@pytest.fixture()
def gate(diary):
    shown = []
    confirm.bind(lambda title, detail: shown.append(title), lambda: None,
                 lambda msg: None)
    confirm.set_origin("pc")
    yield shown
    confirm.bind(None, None, None)
    confirm.cancel_pending("test cleanup")


def test_gate_records_ask_and_accept(gate):
    done = threading.Event()
    result = {}

    def run():
        return "feito"

    confirm.request("shutdown", "Desligar o PC", "mesmo?", run,
                    report=lambda value: (result.update(v=value), done.set()))
    assert gate == ["Desligar o PC"]
    assert journal.recent()[-1]["event"] == "ask"
    assert journal.recent()[-1]["origin"] == "pc"

    confirm.resolve(True)
    assert done.wait(5)
    assert result["v"] == "feito"
    assert journal.recent()[-1]["event"] == "accepted"


def test_gate_records_denial(gate):
    confirm.request("delete_files", "Apagar", "certeza?", lambda: "no")
    confirm.resolve(False)
    assert journal.recent()[-1]["event"] == "denied"


def test_irreversible_key_is_never_silent(gate, monkeypatch):
    monkeypatch.setattr(confirm, "unrestricted_active", lambda: True)
    answer = confirm.request("shutdown", "Desligar", "mesmo?", lambda: "nunca")
    assert "CONFIRMATION_PENDING" in answer
    assert gate == ["Desligar"]
    confirm.cancel_pending("test")


def test_unrestricted_bypass_is_written(gate, monkeypatch):
    monkeypatch.setattr(confirm, "unrestricted_active", lambda: True)
    assert confirm.request("open_page", "Abrir", "", lambda: "ok") == "ok"
    assert journal.recent()[-1]["event"] == "bypassed"


def test_no_interface_refuses_and_records():
    confirm.bind(None, None, None)
    answer = confirm.request("shutdown", "Desligar", "", lambda: "nunca")
    assert "have not done it" in answer
    assert journal.recent()[-1]["event"] == "refused"
