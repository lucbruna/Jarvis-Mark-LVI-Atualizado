import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from actions import reminder
from core import task_store


class ReminderLedgerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ledger_patch = patch.object(task_store, "TASKS_PATH", self.root / "tasks.json")
        self.ledger_patch.start()
        self.script_patch = patch.object(reminder, "_write_notify_script", return_value=self.root / "notify.py")
        self.script_patch.start()
        (self.root / "notify.py").write_text("# test", encoding="utf-8")

    def tearDown(self):
        self.script_patch.stop()
        self.ledger_patch.stop()
        self.temp.cleanup()

    def test_duplicate_reminder_is_not_scheduled_twice(self):
        target = datetime.now() + timedelta(days=2)
        params = {
            "date": target.strftime("%Y-%m-%d"),
            "time": target.strftime("%H:%M"),
            "message": "Test duplicate",
        }
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder, "_schedule_windows", return_value="scheduled-id"
        ) as schedule:
            first = reminder.reminder(params)
            second = reminder.reminder(params)
        self.assertIn("registrado", first)
        self.assertIn("já consta", second)
        schedule.assert_called_once()
        self.assertEqual(task_store.list_tasks()[0]["status"], "scheduled")

    def test_list_action_reads_local_ledger(self):
        task_store.create_task("abc", "2026-12-25T10:00", "Comprar leite", "windows")
        result = reminder.reminder({"action": "list"})
        self.assertIn("Comprar leite", result)
        self.assertIn("pending", result)


if __name__ == "__main__":
    unittest.main()
