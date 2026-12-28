import unittest

from core.session_resumption import is_resumption_rejection


class SessionResumptionClassificationTests(unittest.TestCase):
    def test_explicit_rejected_resume_handle_is_detected(self):
        self.assertTrue(is_resumption_rejection(
            RuntimeError("INVALID_ARGUMENT: session resumption handle is invalid")
        ))

    def test_expired_resume_token_is_detected(self):
        self.assertTrue(is_resumption_rejection(
            RuntimeError("resume token expired; session cannot be resumed")
        ))

    def test_generic_invalid_argument_is_not_misclassified(self):
        self.assertFalse(is_resumption_rejection(
            RuntimeError("INVALID_ARGUMENT: unsupported media_resolution")
        ))

    def test_generic_not_found_is_not_misclassified(self):
        self.assertFalse(is_resumption_rejection(
            RuntimeError("NOT_FOUND: requested tool resource was not found")
        ))

    def test_case_insensitive_detection(self):
        self.assertTrue(is_resumption_rejection(
            RuntimeError("Session Handle EXPIRED")
        ))


if __name__ == "__main__":
    unittest.main()
