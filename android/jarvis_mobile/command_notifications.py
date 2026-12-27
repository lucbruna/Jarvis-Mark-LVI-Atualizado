from __future__ import annotations


class AndroidCommandNotifier:
    """Android notification bridge for completed desktop commands."""

    POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"

    def __init__(self, on_status=None):
        self._context = None
        self._notifier = None
        self._sdk_int = 0
        self._permission_pending = False
        self._foreground = True
        self._on_status = on_status or (lambda _message: None)

    def _load(self):
        if self._notifier is not None:
            return True
        try:
            from jnius import autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            self._sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
            self._context = activity
            self._notifier = autoclass(
                "com.lucbruna.jarvismobile.CommandCompletionNotifier"
            )
            return True
        except Exception:
            return False

    def _has_permission(self):
        if self._sdk_int < 33:
            return True
        from android.permissions import check_permission
        return bool(check_permission(self.POST_NOTIFICATIONS))

    def prepare(self):
        """Request Android 13+ notification consent while the app is visible."""
        if not self._load():
            return False
        if self._sdk_int < 33 or self._has_permission():
            return True
        if self._permission_pending:
            return False

        from android.permissions import request_permissions

        self._permission_pending = True

        def on_result(permissions, grant_results):
            self._permission_pending = False
            granted = (
                bool(permissions)
                and len(grant_results) == len(permissions)
                and all(bool(value) for value in grant_results)
            )
            self._on_status(
                "NOTIFICAÇÕES DE RESPOSTA ATIVADAS"
                if granted else
                "NOTIFICAÇÕES NEGADAS • AS RESPOSTAS CONTINUAM NO APLICATIVO"
            )

        try:
            request_permissions([self.POST_NOTIFICATIONS], on_result)
        except Exception:
            self._permission_pending = False
            self._on_status("NÃO FOI POSSÍVEL SOLICITAR PERMISSÃO DE NOTIFICAÇÕES")
        return False

    def set_foreground(self, foreground: bool):
        self._foreground = bool(foreground)

    def notify_completion(self) -> bool:
        """Post only when the app is backgrounded; never expose response text."""
        if self._foreground or not self._load():
            return False
        try:
            if not self._has_permission():
                return False
            return bool(self._notifier.notifyCompletion(self._context))
        except Exception as exc:
            print(f"[Jarvis Mobile] completion notification failed: {exc}")
            return False
