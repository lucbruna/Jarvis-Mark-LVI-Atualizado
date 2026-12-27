from jarvis_mobile.notifications import AndroidReminderScheduler


def test_android_13_waits_for_notification_consent_before_scheduling():
    scheduler = AndroidReminderScheduler()
    scheduler._load = lambda: True
    scheduler._sdk_int = 33
    scheduler._has_notification_permission = lambda: False
    captured = {}
    scheduler._request_notification_permission = (
        lambda callback: captured.setdefault("callback", callback)
    )
    applied = []
    scheduler._apply = lambda reminders: applied.append(list(reminders)) or True
    reminders = [{"id": 7, "message": "consulta", "due_at": "2099-05-10T09:30:00+00:00"}]

    assert scheduler.sync(reminders) is False
    assert applied == []
    assert scheduler._permission_pending is True

    captured["callback"]([scheduler.POST_NOTIFICATIONS], [True])

    assert applied == [reminders]
    assert scheduler._permission_pending is False
    assert scheduler._pending_reminders == []


def test_android_13_denial_keeps_reminders_unscheduled_and_reports_status():
    statuses = []
    scheduler = AndroidReminderScheduler(on_status=statuses.append)
    scheduler._load = lambda: True
    scheduler._sdk_int = 33
    scheduler._has_notification_permission = lambda: False
    captured = {}
    scheduler._request_notification_permission = (
        lambda callback: captured.setdefault("callback", callback)
    )
    applied = []
    scheduler._apply = lambda reminders: applied.append(list(reminders)) or True

    assert scheduler.sync([{"id": 2}]) is False
    captured["callback"]([scheduler.POST_NOTIFICATIONS], [False])

    assert applied == []
    assert scheduler._pending_reminders == []
    assert any("CONTINUAM SALVOS" in message for message in statuses)


def test_android_12_does_not_request_android_13_notification_permission():
    scheduler = AndroidReminderScheduler()
    scheduler._load = lambda: True
    scheduler._sdk_int = 32
    scheduler._has_notification_permission = lambda: (_ for _ in ()).throw(
        AssertionError("Android 12 must not check the Android 13 runtime permission")
    )
    applied = []
    scheduler._apply = lambda reminders: applied.append(list(reminders)) or True
    reminders = [{"id": 3, "message": "retorno", "due_at": "2099-01-01T10:00:00+00:00"}]

    assert scheduler.sync(reminders) is True
    assert applied == [reminders]
