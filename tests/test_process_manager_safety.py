import unittest
from unittest.mock import patch

from plugins import process_manager


class FakeNoSuchProcess(Exception):
    pass


class FakeTimeoutExpired(Exception):
    pass


class FakeProcess:
    def __init__(self, create_time=100.0, name="notepad.exe"):
        self._create_time = create_time
        self._name = name
        self.terminated = False
        self.killed = False

    def create_time(self):
        return self._create_time

    def name(self):
        return self._name

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def status(self):
        if self.terminated or self.killed:
            raise FakeNoSuchProcess()
        return "running"

    def kill(self):
        self.killed = True


class FakePsutil:
    NoSuchProcess = FakeNoSuchProcess
    TimeoutExpired = FakeTimeoutExpired
    STATUS_ZOMBIE = "zombie"

    def __init__(self, process):
        self.process = process

    def Process(self, pid):
        return self.process


class ProcessTerminationSafetyTests(unittest.TestCase):
    def test_pid_reuse_before_confirmation_refuses_termination(self):
        process = FakeProcess(create_time=200.0)
        fake_ps = FakePsutil(process)
        with patch.object(process_manager, "_ps", return_value=fake_ps):
            with patch.object(process_manager.outcome, "failed", return_value="REFUSED") as failed:
                result = process_manager._kill(
                    4321, "notepad.exe", None, expected_create_time=100.0
                )
        self.assertEqual(result, "REFUSED")
        self.assertFalse(process.terminated)
        failed.assert_called_once()

    def test_changed_process_name_refuses_termination(self):
        process = FakeProcess(create_time=100.0, name="other.exe")
        fake_ps = FakePsutil(process)
        with patch.object(process_manager, "_ps", return_value=fake_ps):
            with patch.object(process_manager.outcome, "failed", return_value="REFUSED"):
                result = process_manager._kill(
                    4321, "notepad.exe", None, expected_create_time=100.0
                )
        self.assertEqual(result, "REFUSED")
        self.assertFalse(process.terminated)

    def test_matching_process_instance_can_be_terminated_and_verified(self):
        process = FakeProcess(create_time=100.0)
        fake_ps = FakePsutil(process)
        with patch.object(process_manager, "_ps", return_value=fake_ps):
            with patch.object(process_manager.outcome, "done", return_value="DONE") as done:
                result = process_manager._kill(
                    4321, "notepad.exe", None, expected_create_time=100.0
                )
        self.assertEqual(result, "DONE")
        self.assertTrue(process.terminated)
        done.assert_called_once()


if __name__ == "__main__":
    unittest.main()
