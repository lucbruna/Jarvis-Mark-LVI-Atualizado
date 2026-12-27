from jarvis_mobile.desktop_task_service import AndroidDesktopTaskService


def test_service_start_is_idempotent_while_active():
    calls = []
    service = AndroidDesktopTaskService()
    service._load = lambda: True
    service._context = object()
    service._service = type("FakeService", (), {
        "start": lambda _self, context: calls.append(context) or True
    })()

    assert service.start() is True
    assert service.start() is True
    assert calls == [service._context]


def test_service_start_failure_does_not_mark_service_active():
    service = AndroidDesktopTaskService()
    service._load = lambda: True
    service._service = type("FakeService", (), {
        "start": lambda *_args: False
    })()

    assert service.start() is False
    assert service._active is False


def test_service_stop_is_safe_and_idempotent():
    calls = []
    service = AndroidDesktopTaskService()
    service._load = lambda: True
    service._active = True
    service._context = object()
    service._service = type("FakeService", (), {
        "stop": lambda _self, context: calls.append(context)
    })()

    service.stop()
    service.stop()

    assert calls == [service._context]
    assert service._active is False
