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
    """Bridge from the offline SQLite reminder store to native Android alarms."""

    def __init__(self):
        self._context = None
        self._receiver = None

    def _load(self):
        if self._receiver is not None:
            return True
        try:
            from jnius import autoclass
            from android.permissions import request_permissions

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            self._context = activity
            self._receiver = autoclass("com.lucbruna.jarvismobile.ReminderReceiver")
            try:
                request_permissions(["android.permission.POST_NOTIFICATIONS"])
            except Exception:
                # Android versions below 13 do not require this runtime permission.
                pass
            return True
        except Exception:
            return False

    def sync(self, reminders: list[dict]) -> bool:
        """Schedule future active reminders and cancel dismissed/expired alarms."""
        if not self._load():
            return False

        schedules, cancellations = build_reminder_alarm_plan(reminders)
        for reminder_id in cancellations:
            self._receiver.cancel(self._context, reminder_id)
        for reminder_id, trigger_at, message in schedules:
            self._receiver.schedule(
                self._context, reminder_id, trigger_at, message
            )
        return True
