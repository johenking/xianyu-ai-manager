"""The audit follows the wrapper; an intentionally preserved old copy is not drift."""
import unittest

from ops.verify_qr_rollback_entry import REMOTE_ROOT, ROLLBACK, assess, entry_from_wrapper


def wrapper(name="activate-reviewed.py", tail='"$@"'):
    return f'#!/bin/sh\nset -eu\nexec python3 {ROLLBACK}/{name} rollback --root {REMOTE_ROOT} {tail}\n'


class RollbackEntryTests(unittest.TestCase):
    def probe(self, active="reviewed"):
        return {
            "wrapper": wrapper(), "wrapper_executable": True,
            "files": {
                "rollback.sh": {"sha256": "wrapper"},
                "activate.py": {"sha256": "executed"},
                "activate-reviewed.py": {"sha256": active},
            },
        }

    def test_preserved_old_copy_does_not_fail_reviewed_entry(self):
        result = assess(self.probe(), "reviewed", "executed")
        self.assertEqual(result["status"], "PASS")
        self.assertTrue(result["historical_file_differs_from_maintenance"])
        self.assertEqual(result["actual_entry"], str(ROLLBACK / "activate-reviewed.py"))

    def test_actual_entry_drift_fails(self):
        result = assess(self.probe("unexpected"), "reviewed", "executed")
        self.assertEqual(result["status"], "FAIL")
        self.assertFalse(result["checks"]["actual_entry_matches_maintenance"])

    def test_wrapper_pointing_to_old_code_is_not_mistaken_for_reviewed_code(self):
        probe = self.probe()
        probe["wrapper"] = wrapper("activate.py")
        self.assertEqual(assess(probe, "reviewed", "executed")["status"], "FAIL")

    def test_implicit_reload_authorization_is_rejected(self):
        with self.assertRaises(ValueError):
            entry_from_wrapper(wrapper(tail='--authorize-additional-reload "$@"'))

    def test_outside_directory_and_extra_shell_commands_are_rejected(self):
        for value in (wrapper("../activate-reviewed.py"), wrapper() + "echo unexpected\n"):
            with self.subTest(wrapper=value), self.assertRaises(ValueError):
                entry_from_wrapper(value)


if __name__ == "__main__":
    unittest.main()
