from jarvis_mobile.command_notifications import AndroidCommandNotifier


def test_completion_notification_is_suppressed_while_app_is_foreground():
    notifier = AndroidCommandNotifier()
    notifier._load = lambda: (_ for _ in ()).throw(
        AssertionError("foreground notifications must not load Android services")
    )

    assert notifier.notify_completion() is False


def test_completion_notification_requires_android_13_permission():
    notifier = AndroidCommandNotifier()
    notifier._foreground = False
    notifier._load = lambda: True
    notifier._sdk_int = 33
    notifier._has_permission = lambda: False
    notifier._notifier = type("FakeNotifier", (), {
        "notifyCompletion": lambda *_args: (_ for _ in ()).throw(
            AssertionError("must not post without permission")
        )
    })()

    assert notifier.notify_completion() is False


def test_completion_notification_posts_when_background_and_authorized():
    calls = []
    notifier = AndroidCommandNotifier()
    notifier._foreground = False
    notifier._load = lambda: True
    notifier._sdk_int = 33
    notifier._has_permission = lambda: True
    notifier._context = object()
    notifier._notifier = type("FakeNotifier", (), {
        "notifyCompletion": lambda _self, context: calls.append(context) or True
    })()

    assert notifier.notify_completion() is True
    assert calls == [notifier._context]
