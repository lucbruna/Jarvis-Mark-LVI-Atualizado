import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import task_store


class DurableTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "scheduled_tasks.json"
        self.patch_path = patch.object(task_store, "TASKS_PATH", self.path)
        self.patch_path.start()

    def tearDown(self):
        self.patch_path.stop()
        self.temp.cleanup()

    def test_create_is_durable_and_idempotent(self):
        first, created = task_store.create_task(
            "task-1", "2026-12-25T09:30", "Test reminder", "windows"
        )
        second, created_again = task_store.create_task(
            "task-1", "2026-12-25T09:30", "Test reminder", "windows"
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertEqual(task_store.find_task("task-1")["status"], "pending")
        self.assertEqual(len(task_store.list_tasks()), 1)

    def test_status_update_persists_scheduler_reference(self):
        task_store.create_task("task-2", "2026-12-25T10:00", "Another", "windows")
        self.assertTrue(task_store.update_task(
            "task-2", "scheduled", scheduler="windows:JARVISReminder_task-2"
        ))
        saved = task_store.find_task("task-2")
        self.assertEqual(saved["status"], "scheduled")
        self.assertEqual(saved["scheduler"], "windows:JARVISReminder_task-2")

    def test_unreadable_ledger_fails_closed(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            task_store.list_tasks()


    def test_elapsed_scheduled_task_is_reported_as_unverified(self):
        from datetime import datetime, timedelta
        due = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="minutes")
        task_store.create_task("past", due, "Past reminder", "windows")
        task_store.update_task("past", "scheduled")
        item = task_store.list_tasks()[0]
        self.assertEqual(item["status"], "due_unverified")
        # The ledger remains truthful: no completion is written without proof.
        self.assertEqual(task_store.find_task("past")["status"], "scheduled")

    def test_remove_task_only_removes_matching_id(self):
        task_store.create_task("keep", "2026-12-25T10:00", "Keep", "windows")
        task_store.create_task("remove", "2026-12-25T11:00", "Remove", "windows")
        self.assertTrue(task_store.remove_task("remove"))
        self.assertIsNone(task_store.find_task("remove"))
        self.assertIsNotNone(task_store.find_task("keep"))


    def test_summary_counts_due_unverified_without_claiming_completion(self):
        from datetime import datetime, timedelta
        due = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="minutes")
        task_store.create_task("summary-past", due, "Past", "windows")
        task_store.update_task("summary-past", "scheduled")
        task_store.create_task("summary-future", "2099-12-25T10:00", "Future", "windows")
        summary = task_store.summarize_tasks()
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["due_unverified"], 1)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(summary["scheduled"], 0)
        self.assertEqual(summary["next_due"], "2099-12-25T10:00")
        self.assertEqual(task_store.find_task("summary-past")["status"], "scheduled")


if __name__ == "__main__":
    unittest.main()
