import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from jarvis_v2 import app


class TestStartupGuidance(unittest.TestCase):
    def test_unconfigured_startup_explains_demo_mode_and_model_setup(self):
        output = io.StringIO()
        with patch.object(app, "Brain") as brain_cls, \
             patch.object(app, "Memory"), \
             patch.object(app, "ToolRegistry"), \
             patch.object(app, "Evolution"), \
             patch("builtins.input", side_effect=EOFError), \
             redirect_stdout(output):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式（尚未配置模型）"
            brain.is_configured = False
            app.main()

        rendered = output.getvalue()
        self.assertIn("本地演示模式", rendered)
        self.assertIn("JARVIS_MODEL_BASE_URL", rendered)
        self.assertIn("JARVIS_MODEL_NAME", rendered)
        self.assertIn("JARVIS_MODEL_API_KEY", rendered)
        self.assertIn("无需 API Key", rendered)

    def test_configured_startup_does_not_show_first_run_setup(self):
        output = io.StringIO()
        with patch.object(app, "Brain") as brain_cls, \
             patch.object(app, "Memory"), \
             patch.object(app, "ToolRegistry"), \
             patch.object(app, "Evolution"), \
             patch("builtins.input", side_effect=EOFError), \
             redirect_stdout(output):
            brain = brain_cls.return_value
            brain.status.return_value = "已配置兼容模型：test-model（尚未验证连通性）"
            brain.is_configured = True
            app.main()

        rendered = output.getvalue()
        self.assertIn("运行模式：已配置兼容模型", rendered)
        self.assertNotIn("首次使用提示", rendered)


if __name__ == "__main__":
    unittest.main()
