from __future__ import annotations

from datetime import datetime


def build_reminder_alarm_plan(reminders: list[dict], now: datetime | None = None):
    """Return native alarm operations without requiring an Android runtime.

    Invalid or expired rows are cancelled so stale alarms cannot outlive their
    corresponding reminder records.
    """
    current = (now or datetime.now().astimezone()).astimezone()
    schedules = []
    cancellations = []
    for reminder in reminders:
        reminder_id = int(reminder["id"])
        try:
            due = datetime.fromisoformat(reminder["due_at"]).astimezone()
        except (TypeError, ValueError):
            cancellations.append(reminder_id)
            continue
        if reminder.get("dismissed") or due <= current:
            cancellations.append(reminder_id)
            continue
        schedules.append((
            reminder_id,
            int(due.timestamp() * 1000),
            str(reminder["message"]),
        ))
    return schedules, cancellations


class AndroidReminderScheduler:
    """Bridge SQLite reminders to Android alarms after notification consent."""

    POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"

    def __init__(self, on_status=None):
        self._context = None
        self._receiver = None
        self._sdk_int = 0
        self._permission_pending = False
        self._pending_reminders = []
        self._on_status = on_status or (lambda _message: None)

    def _load(self):
        if self._receiver is not None:
            return True
        try:
            from jnius import autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            self._sdk_int = int(autoclass("android.os.Build$VERSION").SDK_INT)
            self._context = activity
            self._receiver = autoclass("com.lucbruna.jarvismobile.ReminderReceiver")
            return True
        except Exception:
            return False

    def _has_notification_permission(self):
        from android.permissions import check_permission
        return bool(check_permission(self.POST_NOTIFICATIONS))

    def _request_notification_permission(self, callback):
        from android.permissions import request_permissions
        request_permissions([self.POST_NOTIFICATIONS], callback)

    def _apply(self, reminders: list[dict]) -> bool:
        schedules, cancellations = build_reminder_alarm_plan(reminders)
        try:
            for reminder_id in cancellations:
                self._receiver.cancel(self._context, reminder_id)
            for reminder_id, trigger_at, message in schedules:
                self._receiver.schedule(
                    self._context, reminder_id, trigger_at, message
                )
            return True
        except Exception:
            self._on_status("NÃO FOI POSSÍVEL PROGRAMAR OS LEMBRETES NO ANDROID")
            return False

    def _on_permission_result(self, permissions, grant_results):
        self._permission_pending = False
        granted = (
            bool(permissions)
            and len(grant_results) == len(permissions)
            and all(bool(value) for value in grant_results)
        )
        pending = self._pending_reminders
        self._pending_reminders = []
        if granted:
            if self._apply(pending):
                self._on_status("NOTIFICAÇÕES AUTORIZADAS • LEMBRETES PROGRAMADOS")
        else:
            self._on_status(
                "NOTIFICAÇÕES NÃO AUTORIZADAS • LEMBRETES CONTINUAM SALVOS NO JARVIS"
            )

    def sync(self, reminders: list[dict]) -> bool:
        """Schedule reminders only after Android 13+ notification consent."""
        if not self._load():
            return False

        if self._sdk_int >= 33 and not self._has_notification_permission():
            self._pending_reminders = list(reminders)
            if not self._permission_pending:
                self._permission_pending = True
                try:
                    self._request_notification_permission(self._on_permission_result)
                except Exception:
                    self._permission_pending = False
                    self._pending_reminders = []
                    self._on_status("NÃO FOI POSSÍVEL SOLICITAR PERMISSÃO DE NOTIFICAÇÕES")
            return False

        self._pending_reminders = []
        return self._apply(reminders)
