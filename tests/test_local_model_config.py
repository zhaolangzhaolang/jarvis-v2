import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.brain import Brain
from jarvis_v2.local_model_config import load_preset, save_preset, validate_preset


class LocalModelConfigTests(unittest.TestCase):
    def test_saved_preset_is_used_on_next_start(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"JARVIS_HOME": directory}, clear=True
        ):
            self.assertIsNone(load_preset())
            save_preset(" qwen3.5:4b ", 11434)
            self.assertEqual(load_preset(), ("qwen3.5:4b", 11434))
            brain = Brain()
            self.assertEqual(brain.base_url, "http://127.0.0.1:11434/v1")
            self.assertEqual(brain.model, "qwen3.5:4b")

    def test_environment_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"JARVIS_HOME": directory, "JARVIS_MODEL_BASE_URL": "https://example.invalid/v1",
                         "JARVIS_MODEL_NAME": "custom"}, clear=True
        ):
            save_preset("local", 11434)
            brain = Brain()
            self.assertEqual(brain.model, "custom")
            self.assertEqual(brain.base_url, "https://example.invalid/v1")

    def test_invalid_values_leave_existing_configuration_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-model.json"
            save_preset("first", 11434, path)
            for model, port in [("", 11434), ("a b", 11434), ("model", 0), ("model", 65536)]:
                with self.assertRaises(ValueError):
                    save_preset(model, port, path)
            self.assertEqual(load_preset(path), ("first", 11434))

    def test_corrupt_configuration_does_not_prevent_startup(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"JARVIS_HOME": directory}, clear=True
        ):
            (Path(directory) / "local-model.json").write_text("invalid", encoding="utf-8")
            brain = Brain()
            self.assertFalse(brain.is_configured)
            self.assertIn("配置读取失败", brain.status())

    def test_invalid_json_shape_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local-model.json"
            path.write_text(json.dumps({"model": "local", "port": "11434"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_preset(path)
            with self.assertRaises(ValueError):
                validate_preset("local", True)


if __name__ == "__main__":
    unittest.main()
