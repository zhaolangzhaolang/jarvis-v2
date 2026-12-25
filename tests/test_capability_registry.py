import tempfile
import unittest
from pathlib import Path

from jarvis_v2.capability_registry import CapabilityRegistry


class TestCapabilityVerificationFollowUp(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = CapabilityRegistry(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def register(self):
        return self.registry.register(
            "windows_core", "Windows Core", "1.0", ["tests/test_core.py"],
            proposal_id="proposal-123", dependencies=["memory"],
        )

    def test_timeout_records_investigation_guidance_without_claiming_root_cause(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        result = self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="timeout", exit_code=None, duration_seconds=301,
            summary="test stalled near integration setup",
            task_id="task-123", step_index=4, execution_attempt_id="attempt-123",
        )
        follow_up = result["verification"]["follow_up"]
        self.assertEqual(follow_up["status"], "investigation_required")
        self.assertFalse(follow_up["root_cause_verified"])
        self.assertIn("最后进度", follow_up["next_action"])
        self.assertEqual(result["verification"]["task_id"], "task-123")
        self.assertEqual(result["verification_status"], "timeout")


    def test_failed_verification_can_be_bound_to_persisted_investigation_task(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="failed", exit_code=1, duration_seconds=12,
            summary="assertion failed near startup",
            task_id="task-123", step_index=4, execution_attempt_id="attempt-123",
        )
        linked = self.registry.link_investigation_task(
            "windows_core", "1.0", target="tests/test_core.py",
            execution_attempt_id="attempt-123", investigation_task_id="investigation-123",
        )
        follow_up = linked["verification"]["follow_up"]
        self.assertEqual(follow_up["status"], "investigation_required")
        self.assertEqual(follow_up["investigation_task_id"], "investigation-123")
        self.assertEqual(follow_up["investigation_task_status"], "owner_review_required")
        self.assertFalse(follow_up["root_cause_verified"])
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertEqual(
            restored["verification_history"][-1]["follow_up"]["investigation_task_id"],
            "investigation-123",
        )

    def test_owner_confirmed_root_cause_is_bound_to_original_failure_and_reproduction(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="failed", exit_code=1, duration_seconds=12,
            summary="assertion failed",
            task_id="task-123", step_index=4, execution_attempt_id="original-attempt",
        )
        self.registry.link_investigation_task(
            "windows_core", "1.0", target="tests/test_core.py",
            execution_attempt_id="original-attempt", investigation_task_id="investigation-123",
        )
        diagnosis = {
            "status": "owner_confirmed_pending_registry_sync",
            "root_cause": "初始化顺序错误",
            "reproduction_summary": "复现报告通过",
            "impact": "启动阶段受影响",
            "evidence": ["最新测试报告与目标匹配"],
            "uncertainties": ["低权限环境尚未验证"],
            "evidence_binding": {
                "original_execution_attempt_id": "original-attempt",
                "reproduction_execution_attempt_id": "reproduction-attempt",
                "target": "tests/test_core.py",
                "test_report": {
                    "type": "test_report", "target": "tests/test_core.py",
                    "exit_code": 0, "duration_seconds": 2.0,
                },
            },
            "owner_review": {
                "status": "approved", "note": "已审阅", "reviewed_at": "2026-12-24T00:00:00Z",
            },
        }

        result = self.registry.confirm_investigation_root_cause(
            "windows_core", "1.0",
            investigation_task_id="investigation-123", diagnosis=diagnosis,
        )

        follow_up = result["verification"]["follow_up"]
        self.assertTrue(follow_up["root_cause_verified"])
        self.assertEqual(follow_up["root_cause_diagnosis"]["status"], "owner_confirmed")
        self.assertEqual(
            follow_up["root_cause_diagnosis"]["registry_sync"]["status"], "succeeded"
        )
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertTrue(restored["verification_history"][-1]["follow_up"]["root_cause_verified"])

    def test_registry_rejects_root_cause_for_unrelated_failed_attempt(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="failed", exit_code=1, duration_seconds=12,
            summary="assertion failed",
            task_id="task-123", step_index=4, execution_attempt_id="original-attempt",
        )
        self.registry.link_investigation_task(
            "windows_core", "1.0", target="tests/test_core.py",
            execution_attempt_id="original-attempt", investigation_task_id="investigation-123",
        )
        diagnosis = {
            "status": "owner_confirmed",
            "evidence_binding": {
                "original_execution_attempt_id": "stale-attempt",
                "reproduction_execution_attempt_id": "reproduction-attempt",
                "target": "tests/test_core.py",
                "test_report": {
                    "type": "test_report", "target": "tests/test_core.py",
                    "exit_code": 0, "duration_seconds": 2.0,
                },
            },
            "owner_review": {
                "status": "approved", "note": "已审阅", "reviewed_at": "2026-12-24T00:00:00Z",
            },
        }
        with self.assertRaisesRegex(ValueError, "未绑定当前能力"):
            self.registry.confirm_investigation_root_cause(
                "windows_core", "1.0",
                investigation_task_id="investigation-123", diagnosis=diagnosis,
            )

    def test_investigation_task_must_match_latest_failed_attempt(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="timeout", exit_code=None, duration_seconds=301,
            summary="last progress: browser setup",
            task_id="task-123", step_index=4, execution_attempt_id="attempt-123",
        )
        with self.assertRaisesRegex(ValueError, "完全匹配"):
            self.registry.link_investigation_task(
                "windows_core", "1.0", target="tests/test_core.py",
                execution_attempt_id="stale-attempt", investigation_task_id="investigation-123",
            )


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

    def test_binding_runtime_module_invalidates_previous_approval_and_binds_exact_hash(self):
        import hashlib
        import os
        from unittest.mock import patch

        self.register()
        with tempfile.TemporaryDirectory() as workspace:
            capabilities = Path(workspace) / "capabilities"
            capabilities.mkdir()
            module = capabilities / "hello.py"
            module.write_text("def invoke(arguments):\\n    return 'hello'\\n", encoding="utf-8")
            digest = hashlib.sha256(module.read_bytes()).hexdigest()
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": workspace}):
                passed = self.registry.record_verification(
                    "windows_core", "1.0", target="tests/test_core.py",
                    status="passed", exit_code=0, duration_seconds=1,
                )
                self.assertEqual(passed["verification_status"], "passed")
                self.registry.approve("windows_core", "1.0")
                bound = self.registry.bind_runtime_module(
                    "windows_core", module_path="capabilities/hello.py",
                    tool_name="hello_world", description="Say hello",
                )
        self.assertEqual(bound["runtime_module_sha256"], digest)
        self.assertEqual(bound["runtime_tool_name"], "hello_world")
        self.assertEqual(bound["status"], "planned")
        self.assertEqual(bound["verification_status"], "not_verified")
        self.assertIsNone(bound["owner_approved_at"])
        with self.assertRaisesRegex(ValueError, "capabilities"):
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": workspace}):
                self.registry.bind_runtime_module(
                    "windows_core", module_path="../outside.py",
                    tool_name="outside_tool", description="Outside",
                )

    def test_register_and_restart_persist_metadata(self):
        item = self.register()
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertEqual(restored["name"], "Windows Core")
        self.assertEqual(restored["proposal_id"], "proposal-123")
        self.assertEqual(restored["dependencies"], ["memory"])
        self.assertEqual(restored["status"], "planned")
        self.assertEqual(self.registry.list_capabilities()[0]["capability_id"], item["capability_id"])

    def test_development_task_link_is_persisted_and_keeps_history(self):
        self.register()
        first = self.registry.link_development_task("windows_core", "task-111")
        self.assertEqual(first["development_task_id"], "task-111")
        second = self.registry.link_development_task("windows_core", "task-222")
        self.assertEqual(second["development_task_id"], "task-222")
        self.assertEqual(second["development_task_history"], ["task-111", "task-222"])
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertEqual(restored["development_task_id"], "task-222")
        self.assertEqual(restored["development_task_history"], ["task-111", "task-222"])
        self.assertEqual(restored["status"], "planned")

    def test_verification_records_development_task_and_step_association(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        verified = self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=2.5,
            task_id="task-123", step_index=4, execution_attempt_id="attempt-123",
        )
        self.assertEqual(verified["verification"]["task_id"], "task-123")
        self.assertEqual(verified["verification"]["execution_attempt_id"], "attempt-123")
        self.assertEqual(verified["verification"]["step_index"], 4)
        restored = CapabilityRegistry(self.temp.name).get("windows_core")
        self.assertEqual(restored["verification"]["task_id"], "task-123")
        self.assertEqual(restored["verification"]["step_index"], 4)
        self.assertEqual(restored["verification"]["execution_attempt_id"], "attempt-123")
        self.assertEqual(restored["status"], "planned")

    def test_verification_rejects_task_not_linked_to_capability(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-current")
        with self.assertRaisesRegex(ValueError, "当前能力关联的开发任务"):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=1,
                task_id="task-stale", step_index=4, execution_attempt_id="attempt-stale",
            )

    def test_task_linked_verification_requires_execution_attempt_id(self):
        self.register()
        self.registry.link_development_task("windows_core", "task-123")
        with self.assertRaisesRegex(ValueError, "真实执行尝试 ID"):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=1,
                task_id="task-123", step_index=4,
            )

    def test_verification_rejects_incomplete_or_invalid_task_association(self):
        self.register()
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=1, task_id="task-123",
                execution_attempt_id="attempt-123",
            )
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "windows_core", "1.0", target="tests/test_core.py",
                status="passed", exit_code=0, duration_seconds=1,
                task_id="task-123", step_index=True,
            )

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
        self.assertEqual(result["verification"]["follow_up"]["status"], "investigation_required")
        self.assertFalse(result["verification"]["follow_up"]["root_cause_verified"])
        self.assertIn("复现并确认根因", result["verification"]["follow_up"]["next_action"])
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

    def test_link_proposal_creates_planned_entry_without_fake_acceptance_checks(self):
        item = self.registry.link_proposal("browser", "浏览器能力", "proposal-abc")
        self.assertEqual(item["status"], "planned")
        self.assertEqual(item["acceptance_checks"], [])
        self.assertEqual(item["proposal_id"], "proposal-abc")
        with self.assertRaises(ValueError):
            self.registry.record_verification(
                "browser", "unplanned", target="tests/test_browser.py",
                status="passed", exit_code=0, duration_seconds=1,
            )
        with self.assertRaises(ValueError):
            self.registry.approve("browser", "unplanned")

    def test_linking_new_proposal_preserves_existing_approval_and_contract(self):
        self.register()
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=1,
        )
        approved = self.registry.approve("windows_core", "1.0")
        approved_at = approved["owner_approved_at"]
        linked = self.registry.link_proposal("windows_core", "Different display name", "proposal-new")
        self.assertEqual(linked["status"], "available")
        self.assertEqual(linked["name"], "Windows Core")
        self.assertEqual(linked["acceptance_checks"], ["tests/test_core.py"])
        self.assertEqual(linked["owner_approved_at"], approved_at)
        self.assertEqual(linked["proposal_history"], ["proposal-123", "proposal-new"])

    def test_development_task_link_preserves_capability_approval_and_history(self):
        self.register()
        self.registry.record_verification(
            "windows_core", "1.0", target="tests/test_core.py",
            status="passed", exit_code=0, duration_seconds=1,
        )
        approved = self.registry.approve("windows_core", "1.0")
        approved_at = approved["owner_approved_at"]
        first = self.registry.link_development_task("windows_core", "task-one")
        second = self.registry.link_development_task("windows_core", "task-two")
        self.assertEqual(second["development_task_id"], "task-two")
        self.assertEqual(second["development_task_history"], ["task-one", "task-two"])
        self.assertEqual(second["status"], "available")
        self.assertEqual(second["owner_approved_at"], approved_at)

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
