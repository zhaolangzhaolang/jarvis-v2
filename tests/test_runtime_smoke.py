import unittest
from unittest.mock import patch

from jarvis_v2 import runtime_smoke


class RuntimeSmokeTests(unittest.TestCase):
    def test_report_runs_desktop_check_and_skips_browser_by_default(self):
        with patch.object(runtime_smoke, "check_desktop_shell", return_value={
            "name": "Desktop HUD", "status": "ok", "detail": "initialized",
        }) as desktop_check, patch.object(runtime_smoke, "check_browser") as browser_check:
            report = runtime_smoke.run_smoke()
        desktop_check.assert_called_once_with()
        browser_check.assert_not_called()
        self.assertEqual(report["status"], "ok")
        self.assertFalse(report["network_access"])
        self.assertFalse(report["owner_profile_used"])

    def test_browser_check_can_run_without_tk_in_same_process(self):
        with patch.object(runtime_smoke, "check_desktop_shell") as desktop_check, patch.object(
            runtime_smoke, "check_browser", return_value={
                "name": "Chromium", "status": "ok", "detail": "launched",
            },
        ) as browser_check:
            report = runtime_smoke.run_smoke(include_browser=True, include_desktop=False)
        desktop_check.assert_not_called()
        browser_check.assert_called_once_with()
        self.assertEqual([item["name"] for item in report["checks"]], ["Chromium"])

    def test_recovery_check_is_opt_in_and_runs_when_requested(self):
        with patch.object(runtime_smoke, "check_task_restart_recovery", return_value={
            "name": "Task restart recovery", "status": "ok", "detail": "recovered",
        }) as recovery_check:
            default_report = runtime_smoke.run_smoke()
            recovery_check.assert_not_called()
            recovery_report = runtime_smoke.run_smoke(
                include_desktop=False, include_recovery=True,
            )
        recovery_check.assert_called_once_with()
        self.assertEqual(default_report["checks"][0]["name"], "Desktop HUD")
        self.assertEqual(recovery_report["checks"][0]["name"], "Task restart recovery")

    def test_recovery_check_is_skipped_on_non_windows(self):
        with patch.object(runtime_smoke.sys, "platform", "linux"):
            self.assertEqual(
                runtime_smoke.check_task_restart_recovery()["status"], "skipped",
            )

    def test_failed_runtime_check_returns_error_status(self):
        with patch.object(runtime_smoke, "check_desktop_shell", return_value={
            "name": "Desktop HUD", "status": "error", "detail": "failed",
        }):
            report = runtime_smoke.run_smoke()
        self.assertEqual(report["status"], "error")

    def test_non_windows_checks_are_skipped(self):
        with patch.object(runtime_smoke.sys, "platform", "linux"):
            self.assertEqual(runtime_smoke.check_desktop_shell()["status"], "skipped")
            self.assertEqual(runtime_smoke.check_browser()["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
