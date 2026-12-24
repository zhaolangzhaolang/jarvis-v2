import unittest
from unittest.mock import patch

from jarvis_v2 import windows_apps


class WindowsApplicationLauncherTests(unittest.TestCase):
    def test_launches_only_fixed_command_without_shell(self):
        with (
            patch.object(windows_apps.os, "name", "nt"),
            patch.object(windows_apps.subprocess, "Popen") as popen,
        ):
            result = windows_apps.launch_application("notepad")

        popen.assert_called_once_with(["notepad.exe"], shell=False, close_fds=True)
        self.assertIn("记事本", result)

    def test_rejects_arbitrary_application_ids(self):
        with (
            patch.object(windows_apps.os, "name", "nt"),
            patch.object(windows_apps.subprocess, "Popen") as popen,
        ):
            with self.assertRaisesRegex(ValueError, "不支持该应用"):
                windows_apps.launch_application("powershell -Command whoami")
        popen.assert_not_called()

    def test_non_windows_platform_does_not_launch(self):
        with (
            patch.object(windows_apps.os, "name", "posix"),
            patch.object(windows_apps.subprocess, "Popen") as popen,
        ):
            with self.assertRaisesRegex(RuntimeError, "仅支持 Windows"):
                windows_apps.launch_application("calculator")
        popen.assert_not_called()

    def test_launch_failure_is_reported_as_tool_failure(self):
        with (
            patch.object(windows_apps.os, "name", "nt"),
            patch.object(windows_apps.subprocess, "Popen", side_effect=OSError("missing executable")),
        ):
            with self.assertRaisesRegex(RuntimeError, "启动 记事本 失败"):
                windows_apps.launch_application("notepad")

    def test_non_windows_launch_is_reported_as_unsupported_failure(self):
        with (
            patch.object(windows_apps.os, "name", "posix"),
            patch.object(windows_apps.subprocess, "Popen") as popen,
        ):
            with self.assertRaisesRegex(RuntimeError, "仅支持 Windows"):
                windows_apps.launch_application("calculator")
        popen.assert_not_called()

    def test_catalog_is_fixed_and_reports_platform_support(self):
        with patch.object(windows_apps.os, "name", "nt"):
            result = windows_apps.list_applications()
        self.assertTrue(result["supported_on_current_platform"])
        ids = {item["id"] for item in result["applications"]}
        self.assertEqual(
            ids,
            {"notepad", "calculator", "file_explorer", "paint", "task_manager", "terminal"},
        )


if __name__ == "__main__":
    unittest.main()
