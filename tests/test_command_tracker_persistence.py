from dashboard.command_tracker import CommandTracker


def test_command_tracker_persists_and_recovers(tmp_path):
    path = tmp_path / "command_status.json"
    t = CommandTracker(persist_path=path)
    cid = t.create()
    assert t.update(cid, "submitted", "Encaminhado")
    assert t.update(cid, "completed", "Feito", response="ok")

    t2 = CommandTracker(persist_path=path)
    got = t2.get(cid)
    assert got is not None
    assert got["status"] == "completed"
    assert got["response"] == "ok"
    recent = t2.recent()
    assert any(x["command_id"] == cid for x in recent)
