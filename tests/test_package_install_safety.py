import unittest
from unittest.mock import patch

from plugins import package_install


class PackageInstallSafetyTests(unittest.TestCase):
    def test_package_identifier_rejects_shell_metacharacters(self):
        with patch.object(package_install.subprocess, "run") as run:
            result = package_install.run({"package": "git; whoami"})
        self.assertIn("Invalid package identifier", result)
        run.assert_not_called()

    def test_package_identifier_rejects_command_substitution(self):
        with patch.object(package_install.subprocess, "run") as run:
            result = package_install.run({"package": "$(whoami)"})
        self.assertIn("Invalid package identifier", result)
        run.assert_not_called()

    def test_command_is_argument_list_without_shell(self):
        with patch.object(package_install.subprocess, "run") as run:
            run.return_value.stdout = "installed"
            run.return_value.stderr = ""
            run.return_value.returncode = 0
            result = package_install.run({"package": "Git.Git", "manager": "winget"})
        self.assertIn("installed", result)
        args, kwargs = run.call_args
        self.assertIsInstance(args[0], list)
        self.assertFalse(kwargs["shell"])
        self.assertIn("Git.Git", args[0])


if __name__ == "__main__":
    unittest.main()
