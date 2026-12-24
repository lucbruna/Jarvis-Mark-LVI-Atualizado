from __future__ import annotations

from datetime import datetime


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

        now = datetime.now().astimezone()
        for reminder in reminders:
            reminder_id = int(reminder["id"])
            due = datetime.fromisoformat(reminder["due_at"]).astimezone()
            if reminder["dismissed"] or due <= now:
                self._receiver.cancel(self._context, reminder_id)
                continue
            self._receiver.schedule(
                self._context,
                reminder_id,
                int(due.timestamp() * 1000),
                str(reminder["message"]),
            )
        return True
