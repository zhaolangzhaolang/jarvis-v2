import tempfile
import unittest
from pathlib import Path

from jarvis_v2.capability_registry import CapabilityRegistry


class TestCapabilityRegistry(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = CapabilityRegistry(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def register(self, version="1.0"):
        return self.registry.register(
            "windows_core", "Windows Core", version, ["tests/test_core.py"],
            proposal_id="proposal-123", dependencies=["memory"],
        )

    def test_register_and_restart_persist_metadata(self):
        item = self.register()
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertEqual(restored["name"], "Windows Core")
        self.assertEqual(restored["proposal_id"], "proposal-123")
        self.assertEqual(restored["dependencies"], ["memory"])
        self.assertEqual(restored["status"], "planned")
        self.assertEqual(self.registry.list_capabilities()[0]["capability_id"], item["capability_id"])

    def test_passed_verification_requires_owner_approval(self):
        self.register()
        verified = self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=12.5, summary="all tests passed",
        )
        self.assertEqual(verified["verification_status"], "passed")
        self.assertEqual(verified["status"], "planned")
        approved = self.registry.approve("windows_core", "1.0")
        self.assertEqual(approved["status"], "available")
        self.assertTrue(approved["owner_approved_at"])

    def test_version_change_invalidates_old_verification_and_approval(self):
        self.register()
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=1,
        )
        self.registry.approve("windows_core", "1.0")
        updated = self.register("2.0")
        self.assertEqual(updated["status"], "planned")
        self.assertEqual(updated["verification_status"], "not_verified")
        self.assertIsNone(updated.get("verification"))
        self.assertIsNone(updated.get("owner_approved_at"))
        with self.assertRaises(ValueError):
            self.registry.approve("windows_core", "1.0")
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=1,
            )

    def test_changed_acceptance_checks_invalidate_same_version_verification(self):
        self.register()
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=1,
        )
        self.registry.approve("windows_core", "1.0")
        changed = self.registry.register(
            "windows_core", "Windows Core", "1.0", ["tests/test_core.py", "tests/test_ui.py"],
            proposal_id="proposal-123", dependencies=["memory"],
        )
        self.assertEqual(changed["status"], "planned")
        self.assertEqual(changed["verification_status"], "not_verified")
        self.assertIsNone(changed.get("owner_approved_at"))

    def test_nonfinite_duration_and_boolean_exit_code_cannot_pass(self):
        self.register()
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=float("nan"),
            )
        result = self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=False, duration_seconds=1,
        )
        self.assertEqual(result["verification_status"], "failed")
        with self.assertRaises(ValueError):
            self.registry.approve("windows_core", "1.0")

    def test_timeout_and_failed_test_never_activate_capability(self):
        self.register()
        result = self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=301,
        )
        self.assertEqual(result["verification_status"], "timeout")
        with self.assertRaises(ValueError):
            self.registry.approve("windows_core", "1.0")

    def test_rejects_unregistered_test_target_and_invalid_dependencies(self):
        with self.assertRaises(ValueError):
            self.registry.register("bad", "Bad", "1", ["all"], dependencies=["bad"])
        self.register()
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "windows_core", "1.0", target="all",
                status="passed", exit_code=0, duration_seconds=1,
            )


if __name__ == "__main__":
    unittest.main()
