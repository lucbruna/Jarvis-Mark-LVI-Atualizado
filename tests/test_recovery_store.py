import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import recovery_store


class DurableIncidentJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "incidents.json"
        self.patch_path = patch.object(recovery_store, "INCIDENTS_PATH", self.path)
        self.patch_path.start()

    def tearDown(self):
        self.patch_path.stop()
        self.temp.cleanup()

    def test_repeated_failure_updates_one_active_incident(self):
        first = recovery_store.record_incident(
            "process_snapshot", "unavailable", "Process snapshot unavailable", "error"
        )
        second = recovery_store.record_incident(
            "process_snapshot", "unavailable", "Process snapshot still unavailable", "error"
        )
        self.assertEqual(first["incident_id"], second["incident_id"])
        self.assertEqual(second["occurrences"], 2)
        self.assertEqual(len(recovery_store.list_incidents(status="active")), 1)

    def test_successful_health_check_resolves_active_incident(self):
        recovery_store.record_incident("task_ledger", "unreadable", "Ledger unavailable")
        self.assertEqual(recovery_store.resolve_incident("task_ledger", "unreadable"), 1)
        self.assertEqual(recovery_store.resolve_incident("task_ledger", "unreadable"), 0)
        self.assertEqual(recovery_store.summarize_incidents()["active"], 0)
        self.assertEqual(recovery_store.summarize_incidents()["resolved"], 1)

    def test_incident_history_survives_reopen_and_is_bounded_on_read(self):
        for index in range(3):
            recovery_store.record_incident(
                f"component-{index}", "probe_failed", f"Probe {index} failed"
            )
        self.assertEqual(len(recovery_store.list_incidents(limit=2)), 2)
        self.assertEqual(recovery_store.summarize_incidents()["total"], 3)

    def test_corrupt_journal_fails_closed(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            recovery_store.list_incidents()

    def test_rejects_invalid_severity(self):
        with self.assertRaises(ValueError):
            recovery_store.record_incident("ui", "failed", "Failure", "emergency")


if __name__ == "__main__":
    unittest.main()
