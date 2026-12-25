import threading
import unittest
from unittest.mock import patch

from core import confirm


class ConfirmationGateTests(unittest.TestCase):
    def setUp(self):
        confirm.cancel_pending("test setup")
        self.shown = []
        self.hidden = []
        confirm.bind(
            show=lambda title, detail: self.shown.append((title, detail)),
            hide=lambda: self.hidden.append(True),
            log=lambda _message: None,
        )

    def tearDown(self):
        confirm.cancel_pending("test cleanup")
        confirm.bind(show=None, hide=None, log=None)

    def test_force_confirmation_is_not_bypassed_by_unrestricted_mode(self):
        ran = []
        with patch.object(confirm, "unrestricted_active", return_value=True):
            result = confirm.request(
                "sensitive", "Sensitive action", "Details",
                lambda: ran.append(True) or "done", force=True,
            )
        self.assertIn("[CONFIRMATION_PENDING]", result)
        self.assertEqual(len(self.shown), 1)
        self.assertEqual(ran, [])
        confirm.resolve(False)
        self.assertEqual(ran, [])

    def test_accept_runs_callback_only_after_human_resolution(self):
        completed = threading.Event()
        ran = []
        result = confirm.request(
            "sensitive", "Sensitive action", "Details",
            lambda: ran.append(True) or completed.set() or "done",
            force=True,
        )
        self.assertIn("[CONFIRMATION_PENDING]", result)
        self.assertEqual(ran, [])
        confirm.resolve(True)
        self.assertTrue(completed.wait(2.0))
        self.assertEqual(ran, [True])

    def test_missing_ui_refuses_instead_of_running_action(self):
        confirm.bind(show=None, hide=None, log=None)
        ran = []
        result = confirm.request(
            "sensitive", "Sensitive action", "Details",
            lambda: ran.append(True) or "done",
            force=True,
        )
        self.assertIn("have not done it", result)
        self.assertEqual(ran, [])


if __name__ == "__main__":
    unittest.main()
