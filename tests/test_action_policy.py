import unittest
from unittest.mock import patch

from core.action_policy import request_plugin_confirmation


class PluginActionPolicyTests(unittest.TestCase):
    def test_package_install_requires_forced_human_confirmation(self):
        callback = lambda: "installed"
        with patch("core.action_policy.confirm.pending_title", return_value=""), patch(
            "core.action_policy.confirm.request", return_value="[CONFIRMATION_PENDING]"
        ) as request:
            result = request_plugin_confirmation(
                "package_install", {"package": "Git.Git", "manager": "winget"}, callback
            )
        self.assertEqual(result, "[CONFIRMATION_PENDING]")
        self.assertEqual(request.call_args.kwargs["run"], callback)
        self.assertTrue(request.call_args.kwargs["force"])
        self.assertIn("Git.Git", request.call_args.kwargs["detail"])

    def test_camera_removal_requires_forced_human_confirmation(self):
        with patch("core.action_policy.confirm.pending_title", return_value=""), patch(
            "core.action_policy.confirm.request", return_value="[CONFIRMATION_PENDING]"
        ) as request:
            result = request_plugin_confirmation(
                "residential_vision", {"action": "remove", "camera_id": "front-door"}, lambda: "removed"
            )
        self.assertEqual(result, "[CONFIRMATION_PENDING]")
        self.assertTrue(request.call_args.kwargs["force"])
        self.assertIn("front-door", request.call_args.kwargs["detail"])

    def test_existing_confirmation_blocks_a_second_pending_operation(self):
        with patch("core.action_policy.confirm.pending_title", return_value="Existing action"), patch(
            "core.action_policy.confirm.request"
        ) as request:
            result = request_plugin_confirmation(
                "package_install", {"package": "Git.Git"}, lambda: "installed"
            )
        self.assertIn("[CONFIRMATION_PENDING]", result)
        request.assert_not_called()

    def test_unlisted_reversible_plugin_actions_are_not_intercepted(self):
        self.assertIsNone(request_plugin_confirmation(
            "residential_vision", {"action": "status"}, lambda: "status"
        ))
        self.assertIsNone(request_plugin_confirmation(
            "weather_alerts", {"action": "list"}, lambda: "list"
        ))


if __name__ == "__main__":
    unittest.main()
