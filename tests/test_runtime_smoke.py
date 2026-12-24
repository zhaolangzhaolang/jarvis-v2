import sys
import unittest
from unittest.mock import patch

from jarvis_v2 import runtime_smoke


class RuntimeSmokeTests(unittest.TestCase):
    def test_report_runs_desktop_check_and_skips_browser_by_default(self):
        with patch.object(runtime_smoke, "check_desktop_shell", return_value={
            "name": "Desktop HUD", "status": "ok", "detail": "initialized",
        }) as tkinter_check, patch.object(runtime_smoke, "check_browser") as browser_check:
            report = runtime_smoke.run_smoke()
        tkinter_check.assert_called_once_with()
        browser_check.assert_not_called()
        self.assertEqual(report["status"], "ok")
        self.assertFalse(report["network_access"])
        self.assertFalse(report["owner_profile_used"])

    def test_browser_check_is_included_only_when_requested(self):
        with patch.object(runtime_smoke, "check_desktop_shell", return_value={
            "name": "Desktop HUD", "status": "ok", "detail": "initialized",
        }), patch.object(runtime_smoke, "check_browser", return_value={
            "name": "Chromium", "status": "ok", "detail": "launched",
        }) as browser_check:
            report = runtime_smoke.run_smoke(include_browser=True)
        browser_check.assert_called_once_with()
        self.assertEqual([item["name"] for item in report["checks"]], ["Desktop HUD", "Chromium"])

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
