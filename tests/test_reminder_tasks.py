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



    def test_reconcile_marks_existing_windows_task_as_scheduled(self):
        task_id = "20261226_1030_abcdef123456"
        task_store.create_task(task_id, "2026-12-26T10:30", "Existe", "windows")
        task_store.update_task(task_id, "scheduled")
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder.subprocess, "run"
        ) as run:
            run.return_value.returncode = 0
            result = reminder.reminder({"action": "reconcile"})
        self.assertIn("1 ainda registrado", result)
        self.assertEqual(task_store.find_task(task_id)["status"], "scheduled")
        self.assertEqual(run.call_args.args[0][:4], [
            "schtasks", "/Query", "/TN", f"JARVISReminder_{task_id}"
        ])

    def test_reconcile_marks_missing_scheduler_entry_without_claiming_delivery(self):
        task_id = "20261226_1030_abcdef123456"
        task_store.create_task(task_id, "2026-12-26T10:30", "Ausente", "windows")
        task_store.update_task(task_id, "scheduled")
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder.subprocess, "run"
        ) as run:
            run.return_value.returncode = 1
            run.return_value.stdout = ""
            run.return_value.stderr = "ERROR: The system cannot find the file specified."
            result = reminder.reminder({"action": "reconcile"})
        self.assertIn("1 ausente", result)
        self.assertIn("não significa que a notificação foi entregue", result)
        self.assertEqual(task_store.find_task(task_id)["status"], "missing")


    def test_reconcile_does_not_mark_access_denied_as_missing(self):
        task_id = "20261226_1030_abcdef123456"
        task_store.create_task(task_id, "2026-12-26T10:30", "Acesso negado", "windows")
        task_store.update_task(task_id, "scheduled")
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder.subprocess, "run"
        ) as run:
            run.return_value.returncode = 1
            run.return_value.stdout = ""
            run.return_value.stderr = "Access is denied."
            result = reminder.reminder({"action": "reconcile"})
        self.assertIn("1 sem diagnóstico conclusivo", result)
        self.assertEqual(task_store.find_task(task_id)["status"], "scheduled")

    def test_cancel_deletes_windows_task_and_preserves_history(self):
        task_id = "20261226_1030_abcdef123456"
        task_store.create_task(task_id, "2026-12-26T10:30", "Cancelar teste", "windows")
        task_store.update_task(task_id, "scheduled", scheduler="windows:task")
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder.subprocess, "run"
        ) as run, patch.object(reminder, "_scripts_dir", return_value=self.root):
            run.return_value.returncode = 0
            result = reminder.reminder({"action": "cancel", "task_id": task_id})
        self.assertIn("cancelado", result)
        self.assertEqual(task_store.find_task(task_id)["status"], "cancelled")
        self.assertEqual(run.call_args.args[0], [
            "schtasks", "/Delete", "/TN", f"JARVISReminder_{task_id}", "/F"
        ])

    def test_failed_os_cancellation_does_not_change_ledger(self):
        task_id = "20261226_1030_abcdef123456"
        task_store.create_task(task_id, "2026-12-26T10:30", "Cancelar teste", "windows")
        task_store.update_task(task_id, "scheduled")
        with patch.object(reminder, "_get_os", return_value="windows"), patch.object(
            reminder.subprocess, "run"
        ) as run:
            run.return_value.returncode = 1
            result = reminder.reminder({"action": "cancel", "task_id": task_id})
        self.assertIn("não confirmou", result)
        self.assertEqual(task_store.find_task(task_id)["status"], "scheduled")

    def test_cancel_rejects_arbitrary_task_name(self):
        with patch.object(reminder.subprocess, "run") as run:
            ok, message = reminder._cancel_windows("anything /Delete")
        self.assertFalse(ok)
        self.assertIn("inválido", message)
        run.assert_not_called()

    def test_cancel_unknown_task_does_not_touch_scheduler(self):
        with patch.object(reminder.subprocess, "run") as run:
            result = reminder.reminder({"action": "cancel", "task_id": "20261226_1030_abcdef123456"})
        self.assertIn("Não encontrei", result)
        run.assert_not_called()

    def test_list_action_reads_local_ledger(self):
        task_store.create_task("abc", "2026-12-25T10:00", "Comprar leite", "windows")
        result = reminder.reminder({"action": "list"})
        self.assertIn("Comprar leite", result)
        self.assertIn("pending", result)
        self.assertIn("ID: abc", result)


if __name__ == "__main__":
    unittest.main()
