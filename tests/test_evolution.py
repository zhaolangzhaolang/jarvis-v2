"""Tests for reviewable upgrade planning."""
from __future__ import annotations
import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from jarvis_v2.evolution import Evolution

class EvolutionTests(unittest.TestCase):
    def test_plan_saves_goal_analysis_and_acceptance_criteria(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"JARVIS_HOME": directory}):
                path = Evolution().plan("增加网页搜索", "Python 模块：\n- app.py", "1. 增加适配器。\n2. 编写测试。")
            content = path.read_text(encoding="utf-8")
            self.assertTrue(path.is_file())
            self.assertIn("增加网页搜索", content)
            self.assertIn("app.py", content)
            self.assertIn("验收标准", content)
            self.assertIn("不会自动修改代码", content)

    def test_plan_requires_goal_and_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"JARVIS_HOME": directory}):
                evolution = Evolution()
                with self.assertRaises(ValueError):
                    evolution.plan("", "report")
                with self.assertRaises(ValueError):
                    evolution.plan("goal", "")

if __name__ == "__main__":
    unittest.main()
