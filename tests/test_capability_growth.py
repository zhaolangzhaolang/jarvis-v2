"""Tests for capability growth proposal generation."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis_v2.capability_growth import CapabilityGrowthEngine
from jarvis_v2.evolution import Evolution


class CapabilityGrowthEngineTests(unittest.TestCase):
    def test_detected_gap_creates_reviewable_proposal_with_experience_context(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"JARVIS_HOME": directory}):
            lookup = Mock(return_value="历史经验：先评估浏览器接口，再编写隔离测试。")
            engine = CapabilityGrowthEngine(Evolution(), experience_lookup=lookup)
            result = engine.propose_for_gap(
                "整理网页资料",
                {"capability_gaps": ["browser"]},
                {"decision": "capability_gap", "reason": "当前没有浏览器工具"},
            )
            self.assertEqual(result["status"], "proposal_created")
            self.assertFalse(result["deployment_authorized"])
            self.assertFalse(result["installation_performed"])
            content = Path(result["path"]).read_text(encoding="utf-8")
            self.assertIn("browser", content)
            self.assertIn("历史经验", content)
            self.assertIn("等待主人审阅", content)
            lookup.assert_called_once()

    def test_no_gap_does_not_create_a_proposal(self):
        evolution = Mock()
        engine = CapabilityGrowthEngine(evolution, experience_lookup=Mock())
        result = engine.propose_for_gap(
            "普通问答", {"capability_gaps": []}, {"decision": "gather_evidence"}
        )
        self.assertIsNone(result)
        evolution.propose.assert_not_called()

    def test_gap_decision_without_gap_metadata_does_not_create_a_proposal(self):
        evolution = Mock()
        engine = CapabilityGrowthEngine(evolution, experience_lookup=Mock())
        result = engine.propose_for_gap(
            "网页任务", None, {"decision": "capability_gap"}
        )
        self.assertIsNone(result)
        evolution.propose.assert_not_called()


if __name__ == "__main__":
    unittest.main()
