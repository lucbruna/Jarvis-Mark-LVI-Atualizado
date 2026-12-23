"""core/permissions: denials reach the log; ordinary failures do not."""
import unittest

from core import permissions as perm


class PermissionsTest(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.shows = []
        perm.bind(show=lambda t, x: self.shows.append(t), log=self.logs.append)
        perm.reset()

    def tearDown(self):
        perm.bind(show=None, log=None)
        perm.reset()

    def test_permission_denied_result_is_logged(self):
        perm.note("file_controller", 'failed: Permission denied [WinError 5] reading "C:\\Windows\\System32\\config"')
        self.assertEqual(len(self.logs), 1)
        self.assertIn("file_controller", self.logs[0])

    def test_ok_result_is_silent(self):
        perm.note("web_search", "status=done results=3")
        self.assertEqual(self.logs, [])

    def test_ordinary_could_not_is_not_a_denial(self):
        # LVIII trimmed the fork's vague markers: ordinary failures must not
        # be labelled permission denials in the activity log.
        perm.note("open_app", "Could not open the app (not installed).")
        self.assertEqual(self.logs, [])

    def test_permission_error_exception_is_authoritative(self):
        self.assertTrue(perm.looks_denied("", exc=PermissionError("denied")))
        perm.note("computer_settings", "failed", exc=PermissionError("denied"))
        self.assertEqual(len(self.logs), 1)

    def test_banner_is_rate_limited_per_tool(self):
        msg = "Permission denied [WinError 5]"
        perm.note("desktop_control", msg)
        perm.note("desktop_control", msg)
        self.assertEqual(len(self.shows), 1)   # second one inside cooldown
        perm.reset()
        perm.note("desktop_control", msg)
        self.assertEqual(len(self.shows), 2)


if __name__ == "__main__":
    unittest.main()
