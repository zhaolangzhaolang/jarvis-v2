"""Tests for capability growth proposal generation."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis_v2.capability_growth import CapabilityGrowthEngine
from jarvis_v2.capability_registry import CapabilityRegistry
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

    def test_gap_proposal_is_linked_to_registry_without_activation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"JARVIS_HOME": directory}):
            registry = CapabilityRegistry(directory)
            engine = CapabilityGrowthEngine(
                Evolution(), experience_lookup=Mock(return_value="无"),
                capability_registry=registry,
            )
            result = engine.propose_for_gap(
                "整理网页资料",
                {"capability_gaps": ["browser"]},
                {"decision": "capability_gap", "reason": "缺少浏览器工具"},
            )
            self.assertEqual(result["status"], "proposal_created")
            self.assertEqual(result["linked_capabilities"][0]["capability_id"], "browser")
            item = registry.get("browser")
            self.assertEqual(item["status"], "planned")
            self.assertEqual(item["proposal_id"], result["proposal_id"])
            self.assertEqual(item["acceptance_checks"], [])
            self.assertIsNone(item["owner_approved_at"])
            self.assertFalse(result["deployment_authorized"])
            registry.link_proposal("browser", "浏览器能力", result["proposal_id"])
            self.assertEqual(registry.get("browser")["proposal_history"], [result["proposal_id"]])

    def test_repeated_gap_reuses_existing_owner_review_proposal(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"JARVIS_HOME": directory}):
            registry = CapabilityRegistry(directory)
            evolution = Evolution()
            propose = evolution.propose
            calls = []
            def tracked_propose(goal, context=""):
                calls.append((goal, context))
                return propose(goal, context)
            evolution.propose = tracked_propose
            engine = CapabilityGrowthEngine(
                evolution, experience_lookup=Mock(return_value="经验参考"),
                capability_registry=registry,
            )
            plan = {"capability_gaps": ["browser"]}
            review = {"decision": "capability_gap", "reason": "缺少浏览器工具"}
            first = engine.propose_for_gap("整理网页资料", plan, review)
            second = engine.propose_for_gap("继续整理网页资料", plan, review)
            self.assertEqual(first["status"], "proposal_created")
            self.assertEqual(second["status"], "proposal_reused")
            self.assertEqual(second["proposal_id"], first["proposal_id"])
            self.assertEqual(second["path"], first["path"])
            self.assertEqual(len(calls), 1)
            item = registry.get("browser")
            self.assertEqual(item["status"], "planned")
            self.assertIsNone(item["owner_approved_at"])
            self.assertEqual(item["proposal_history"], [first["proposal_id"]])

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
