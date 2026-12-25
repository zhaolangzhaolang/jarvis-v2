import io
import os
import unittest
import urllib.error
from unittest.mock import patch

from jarvis_v2 import local_launcher


class LocalLauncherTests(unittest.TestCase):
    @patch.object(local_launcher.urllib.request, "urlopen")
    def test_model_list_is_checked_without_generation(self, open_url):
        open_url.return_value = io.BytesIO(b'{"models":[{"name":"qwen3.5:4b"}]}')
        ready, _ = local_launcher.check_model("qwen3.5:4b", 11434)
        self.assertTrue(ready)
        open_url.assert_called_once_with("http://127.0.0.1:11434/api/tags", timeout=5)

    @patch.object(local_launcher.urllib.request, "urlopen")
    def test_missing_model_and_unavailable_service(self, open_url):
        open_url.return_value = io.BytesIO(b'{"models":[]}')
        ready, message = local_launcher.check_model("example", 11434)
        self.assertFalse(ready)
        self.assertIn("ollama pull example:latest", message)
        open_url.side_effect = urllib.error.URLError("offline")
        self.assertFalse(local_launcher.check_model("example", 11434)[0])

    @patch.object(local_launcher.urllib.request, "urlopen")
    def test_malformed_response_is_reported(self, open_url):
        open_url.return_value = io.BytesIO(b'not json')
        self.assertFalse(local_launcher.check_model("example", 11434)[0])

    def test_child_environment_preserves_parent_and_data_by_default(self):
        with patch.dict(os.environ, {"JARVIS_HOME": "existing", "JARVIS_MODEL_API_KEY": "old"}):
            env = local_launcher.launch_environment("example", 12345, None)
            self.assertEqual(env["JARVIS_HOME"], "existing")
            self.assertEqual(env["JARVIS_MODEL_BASE_URL"], "http://127.0.0.1:12345/v1")
            self.assertEqual(env["JARVIS_MODEL_NAME"], "example")
            self.assertNotIn("JARVIS_MODEL_API_KEY", env)
            self.assertEqual(os.environ["JARVIS_MODEL_API_KEY"], "old")

    @patch.object(local_launcher.subprocess, "run")
    @patch.object(local_launcher, "check_model", return_value=(True, "ready"))
    def test_check_does_not_launch(self, check, run):
        self.assertEqual(local_launcher.main(["--check"]), 0)
        run.assert_not_called()

    @patch.object(local_launcher.subprocess, "run")
    @patch.object(local_launcher, "check_model", return_value=(False, "offline"))
    def test_unavailable_model_does_not_launch(self, check, run):
        self.assertEqual(local_launcher.main([]), 1)
        run.assert_not_called()

    @patch.object(local_launcher.subprocess, "run")
    @patch.object(local_launcher, "check_model", return_value=(True, "ready"))
    def test_cli_launch_uses_selected_model(self, check, run):
        run.return_value.returncode = 7
        self.assertEqual(local_launcher.main(["--cli", "--model", "example", "--port", "12345"]), 7)
        self.assertEqual(run.call_args.args[0][1:], ["-m", "jarvis_v2"])
        self.assertEqual(run.call_args.kwargs["env"]["JARVIS_MODEL_NAME"], "example")
        check.assert_called_once_with("example", 12345)


if __name__ == "__main__":
    unittest.main()
