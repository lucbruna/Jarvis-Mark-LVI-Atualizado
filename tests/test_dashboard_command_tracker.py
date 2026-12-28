from dashboard.command_tracker import CommandTracker


def test_command_tracker_tracks_dispatch_without_storing_command_text():
    tracker = CommandTracker()
    command_id = tracker.create()

    queued = tracker.get(command_id)
    assert queued["status"] == "queued"
    assert "text" not in queued

    assert tracker.update(command_id, "dispatching", "Executor recebeu o comando.")
    assert tracker.get(command_id)["status"] == "dispatching"

    assert tracker.update(command_id, "submitted", "Encaminhado à sessão de IA.")
    submitted = tracker.get(command_id)
    assert submitted["status"] == "submitted"
    assert submitted["message"] == "Encaminhado à sessão de IA."


def test_command_tracker_rejects_unknown_status_and_unknown_id():
    tracker = CommandTracker()
    command_id = tracker.create()

    try:
        tracker.update(command_id, "invalid-status")
    except ValueError as exc:
        assert "Invalid" in str(exc)
    else:
        raise AssertionError("Unknown status must be rejected")

    assert tracker.get("f" * 32) is None
    assert tracker.update("f" * 32, "failed", "not found") is False


def test_command_tracker_prunes_expired_records(monkeypatch):
    import dashboard.command_tracker as module

    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    tracker = CommandTracker(ttl_seconds=60)
    command_id = tracker.create()
    now[0] += 61

    assert tracker.get(command_id) is None



def test_command_tracker_stores_bounded_final_response():
    tracker = CommandTracker()
    command_id = tracker.create()

    assert tracker.update(command_id, "completed", "Resposta pronta.", response="Olá do PC")
    result = tracker.get(command_id)
    assert result["status"] == "completed"
    assert result["response"] == "Olá do PC"

    assert tracker.update(command_id, "completed", response="x" * 13000)
    assert len(tracker.get(command_id)["response"]) == 12000



def test_command_tracker_terminal_status_cannot_be_overwritten_by_late_ack():
    tracker = CommandTracker()
    command_id = tracker.create()

    assert tracker.update(command_id, "completed", "Pronto.", response="Resposta")
    assert tracker.update(command_id, "submitted", "Aguardando") is False
    result = tracker.get(command_id)
    assert result["status"] == "completed"
    assert result["response"] == "Resposta"



def test_command_tracker_separates_delivery_from_execution_confidence():
    tracker = CommandTracker()
    command_id = tracker.create()

    assert tracker.update(
        command_id,
        "completed",
        "Resposta recebida; ação não confirmada.",
        response="Acredito que abri o aplicativo.",
        execution_status="unverified",
    )
    result = tracker.get(command_id)
    assert result["status"] == "completed"
    assert result["execution_status"] == "unverified"
    assert result["response"] == "Acredito que abri o aplicativo."


def test_command_tracker_rejects_invalid_execution_confidence():
    tracker = CommandTracker()
    command_id = tracker.create()

    try:
        tracker.update(command_id, "completed", execution_status="probably")
    except ValueError as exc:
        assert "execution status" in str(exc)
    else:
        raise AssertionError("Invalid execution status must be rejected")
