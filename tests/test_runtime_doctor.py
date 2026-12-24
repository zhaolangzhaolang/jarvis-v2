import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2 import runtime_doctor


class RuntimeDoctorTests(unittest.TestCase):
    def test_report_is_read_only_and_contains_expected_components(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "jarvis-home"
            with patch.dict(os.environ, {"JARVIS_HOME": str(home)}, clear=False):
                report = runtime_doctor.runtime_diagnostics()
            self.assertTrue(report["read_only"])
            self.assertEqual(
                [item["name"] for item in report["checks"]],
                ["Python", "Tkinter", "Playwright", "Chromium", "JARVIS 数据目录"],
            )
            self.assertFalse(home.exists())

    def test_missing_optional_browser_dependencies_are_warnings(self):
        with patch.object(runtime_doctor, "_module_available", return_value=False), \\
             patch.object(runtime_doctor, "_data_directory_check", return_value=("ok", "writable")), \\
             patch.object(runtime_doctor.sys, "platform", "linux"):
            report = runtime_doctor.runtime_diagnostics()
        statuses = {item["name"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["Playwright"], "warning")
        self.assertEqual(statuses["Chromium"], "warning")
        self.assertEqual(statuses["Tkinter"], "warning")
        self.assertEqual(report["status"], "warning")

    def test_windows_without_tkinter_is_a_required_error(self):
        with patch.object(runtime_doctor, "_module_available", return_value=False), \\
             patch.object(runtime_doctor, "_data_directory_check", return_value=("ok", "writable")), \\
             patch.object(runtime_doctor.sys, "platform", "win32"):
            report = runtime_doctor.runtime_diagnostics()
        tkinter = next(item for item in report["checks"] if item["name"] == "Tkinter")
        self.assertEqual(tkinter["status"], "error")
        self.assertEqual(report["status"], "error")

    def test_chromium_detection_requires_an_executable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            version = root / "chromium-1234" / "chrome-win"
            version.mkdir(parents=True)
            self.assertFalse(runtime_doctor._chromium_installed(root))
            (version / "chrome.exe").write_bytes(b"")
            self.assertTrue(runtime_doctor._chromium_installed(root))

    def test_formatter_states_that_diagnostics_are_read_only(self):
        report = {
            "status": "warning", "platform": "Windows test",
            "checks": [{"name": "Playwright", "status": "warning", "detail": "not installed"}],
        }
        rendered = runtime_doctor.format_runtime_diagnostics(report)
        self.assertIn("Runtime Doctor", rendered)
        self.assertIn("只读", rendered)
        self.assertIn("不会安装依赖", rendered)


if __name__ == "__main__":
    unittest.main()
