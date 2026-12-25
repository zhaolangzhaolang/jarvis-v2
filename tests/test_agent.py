import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock

from jarvis_v2.agent import AgentOrchestrator
from jarvis_v2.capability_registry import CapabilityRegistry
from jarvis_v2.tasks import TaskStore


class AgentOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.agent = AgentOrchestrator(self.store)
        self.task = {"id": "task123", "goal": "完成一个目标"}
        self.step = {"index": 1, "description": "执行当前步骤"}
        self.store.start_step_attempt.return_value = {"id": "attempt123"}
        self.store.finish_step_attempt.return_value = {
            "id": "task123",
            "steps": [{
                "index": 1,
                "status": "in_progress",
                "execution_attempts": [{"id": "attempt123", "status": "reported"}],
            }],
        }

    def test_runs_exactly_one_step_and_persists_report_without_completing_it(self):
        execute = Mock(return_value="已检查当前步骤")
        prepared = {"status": "ready", "task": self.task, "step": self.step}

        result = self.agent.run_one_step(
            "task123",
            prepare_step=Mock(return_value=prepared),
            build_prompt=Mock(return_value="只执行第一步"),
            execute=execute,
            verify_evidence=Mock(return_value={
                "status": "needs_review", "verified_checks": [],
                "issues": ["缺少必需证据"], "ready_for_owner_review": False,
                "goal_completed": False,
            }),
        )

        execute.assert_called_once()
        self.store.start_step_attempt.assert_called_once_with("task123", 1)
        self.store.record_step_result.assert_not_called()
        self.store.finish_step_attempt.assert_called_once_with(
            "task123", 1, "attempt123", "reported", "已检查当前步骤",
            tool_events=[],
        )
        self.assertEqual(result["status"], "reported")
        self.assertEqual(result["step"]["status"], "in_progress")
        self.assertEqual(result["attempt"]["status"], "reported")
        self.assertFalse(result["verification"]["goal_completed"])

    def test_non_ready_state_does_not_start_an_attempt(self):
        prepare = Mock(return_value={"status": "needs_review", "task": self.task, "step": self.step})
        execute = Mock()

        result = self.agent.run_one_step(
            "task123", prepare_step=prepare,
            build_prompt=Mock(), execute=execute,
            verify_evidence=Mock(),
        )

        self.assertEqual(result["status"], "needs_review")
        self.store.start_step_attempt.assert_not_called()
        execute.assert_not_called()


    def test_capability_plan_is_added_to_step_prompt(self):
        planner = Mock()
        planner.plan.return_value = {"status": "routed"}
        planner.prompt_context.return_value = "优先考虑 run_tests"
        agent = AgentOrchestrator(self.store, planner=planner)
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        build_prompt = Mock(return_value="prompt")
        execute = Mock(return_value="done")
        agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=build_prompt, execute=execute,
            verify_evidence=Mock(return_value={"status": "needs_review"}),
        )
        planner.plan.assert_called_once_with("完成一个目标 执行当前步骤")
        self.assertEqual(build_prompt.call_args.args[1]["capability_plan_context"], "优先考虑 run_tests")
        self.assertEqual(execute.call_args.args[2], {"status": "routed"})

    def test_dynamic_planner_receives_execution_evidence_and_returns_next_action(self):
        dynamic = Mock()
        dynamic.review.return_value = {
            "decision": "owner_review",
            "recommended_action": "主人复核后继续",
            "reason": "证据已核验",
            "may_advance": False,
            "next_step_after_owner_confirmation": {"index": 2, "description": "下一步"},
        }
        agent = AgentOrchestrator(self.store, dynamic_planner=dynamic)
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        verification = {"status": "evidence_verified", "ready_for_owner_review": True, "issues": []}
        result = agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=Mock(return_value="prompt"),
            execute=Mock(return_value="done"),
            verify_evidence=Mock(return_value=verification),
        )
        dynamic.review.assert_called_once()
        self.assertEqual(dynamic.review.call_args.args[2], verification)
        self.assertEqual(result["execution_review"]["decision"], "owner_review")
        self.assertFalse(result["execution_review"]["may_advance"])

    def test_capability_gap_generates_reviewable_growth_proposal(self):
        planner = Mock()
        planner.plan.return_value = {"status": "routed", "capability_gaps": ["browser"]}
        planner.prompt_context.return_value = "当前缺少浏览器能力"
        growth = Mock()
        growth.propose_for_gap.return_value = {
            "status": "proposal_created", "deployment_authorized": False,
            "installation_performed": False, "path": "proposal.md",
        }
        agent = AgentOrchestrator(self.store, planner=planner, growth_engine=growth)
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        result = agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=Mock(return_value="prompt"), execute=Mock(return_value="done"),
            verify_evidence=Mock(return_value={"status": "needs_review", "issues": []}),
        )
        growth.propose_for_gap.assert_called_once()
        self.assertEqual(result["growth_proposal"]["status"], "proposal_created")

    def test_capability_gap_creates_one_persisted_owner_review_task(self):
        with tempfile.TemporaryDirectory() as directory:
            proposal_root = Path(directory) / "proposals"
            proposal_root.mkdir()
            proposal_path = proposal_root / "proposal-123.md"
            proposal_path.write_text(
                "# 能力提案\n\n## 目标\n增加本地浏览器自动化能力\n",
                encoding="utf-8",
            )
            store = TaskStore(directory)
            registry = CapabilityRegistry(directory)
            registry.link_proposal("browser", "浏览器能力", "proposal-123")
            growth = Mock()
            growth.evolution.proposals = proposal_root
            growth.capability_registry = registry
            agent = AgentOrchestrator(store, growth_engine=growth)
            proposal = {
                "status": "proposal_created",
                "proposal_id": "proposal-123",
                "path": str(proposal_path),
                "linked_capabilities": [{"capability_id": "browser"}],
            }

            first = agent._ensure_capability_development_task(proposal)
            second = agent._ensure_capability_development_task(proposal)

            self.assertEqual(first["status"], "task_created")
            self.assertEqual(second, {"status": "task_reused", "task_id": first["task_id"]})
            saved = store.get(first["task_id"])
            self.assertEqual(saved["status"], "pending")
            self.assertNotIn("plan_approval", saved)
            self.assertEqual(len(saved["steps"]), 5)
            self.assertEqual(saved["steps"][1]["depends_on"], [1])
            self.assertEqual(saved["steps"][2]["depends_on"], [2])
            self.assertEqual(saved["steps"][3]["depends_on"], [3])
            self.assertEqual(saved["steps"][4]["depends_on"], [4])
            self.assertEqual(saved["steps"][0]["required_evidence"], ["file_inspection"])
            self.assertEqual(saved["steps"][1]["required_evidence"], ["file_inspection"])
            self.assertEqual(saved["steps"][2]["required_evidence"], ["file_batch"])
            self.assertEqual(saved["steps"][3]["required_evidence"], ["test_report"])
            self.assertIn("主人必须在确认本步骤前完成运行时模块绑定", saved["steps"][3]["description"])
            self.assertEqual(saved["steps"][4]["required_evidence"], ["file_inspection"])
            self.assertEqual(saved["steps"][0]["execution_policy"], "read_only_evidence")
            self.assertEqual(saved["steps"][1]["execution_policy"], "read_only_evidence")
            self.assertEqual(saved["steps"][2]["execution_policy"], "owner_approved_repair_proposal")
            self.assertNotIn("execution_policy", saved["steps"][3])
            self.assertEqual(saved["steps"][4]["execution_policy"], "read_only_evidence")
            self.assertEqual(saved["context"]["type"], "capability_proposal")
            self.assertEqual(saved["context"]["proposal_id"], "proposal-123")
            self.assertEqual(saved["context"]["capability_ids"], ["browser"])
            self.assertEqual(
                saved["context"]["capability_versions"]["browser"],
                registry.get("browser").get("version"),
            )
            self.assertIn("增加本地浏览器自动化能力", saved["goal"])
            self.assertEqual(registry.get("browser")["development_task_id"], first["task_id"])
            self.assertEqual(registry.get("browser")["development_task_history"], [first["task_id"]])

    def test_capability_proposal_task_rejects_path_outside_proposal_store(self):
        with tempfile.TemporaryDirectory() as directory:
            proposal_root = Path(directory) / "proposals"
            proposal_root.mkdir()
            outside = Path(directory) / "outside.md"
            outside.write_text("## 目标\n不可信提案", encoding="utf-8")
            growth = Mock()
            growth.evolution.proposals = proposal_root
            agent = AgentOrchestrator(TaskStore(directory), growth_engine=growth)

            result = agent._ensure_capability_development_task({
                "status": "proposal_created",
                "proposal_id": "outside",
                "path": str(outside),
            })

            self.assertIsNone(result)
            self.assertEqual(agent.task_store.list_tasks(), [])

    def test_knowledge_conflicts_are_passed_to_read_only_execution_review(self):
        reasoner = Mock()
        analysis = {"fact_conflicts": [{"keys": ["old", "new"]}], "experience_conflicts": []}
        reasoner.analyze.return_value = analysis
        reasoner.prompt_context.return_value = "知识只读上下文"
        dynamic = Mock()
        dynamic.review.return_value = {"decision": "gather_evidence", "may_advance": False}
        agent = AgentOrchestrator(self.store, dynamic_planner=dynamic, knowledge_reasoner=reasoner)
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        build_prompt = Mock(return_value="prompt")
        agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=build_prompt, execute=Mock(return_value="done"),
            verify_evidence=Mock(return_value={"status": "needs_review", "issues": []}),
        )
        self.assertEqual(build_prompt.call_args.args[1]["knowledge_context"], "知识只读上下文")
        self.assertEqual(dynamic.review.call_args.args[4], analysis)

    def test_verification_io_failure_is_reported_as_needs_review(self):
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        verify = Mock(side_effect=OSError("workspace temporarily unavailable"))

        result = self.agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=Mock(return_value="prompt"),
            execute=Mock(return_value="completed tool loop"),
            verify_evidence=verify,
        )

        self.assertEqual(result["status"], "reported")
        self.assertEqual(result["verification"]["status"], "needs_review")
        self.assertFalse(result["verification"]["ready_for_owner_review"])
        self.assertFalse(result["verification"]["goal_completed"])
        self.assertIn("OSError", result["verification"]["issues"][0])
        self.store.finish_step_attempt.assert_called_once_with(
            "task123", 1, "attempt123", "reported", "completed tool loop",
            tool_events=[],
        )
        verify.assert_called_once()

    def test_execution_failure_is_persisted_and_not_retried(self):
        prepare = Mock(return_value={"status": "ready", "task": self.task, "step": self.step})
        execute = Mock(side_effect=RuntimeError("model unavailable"))

        with self.assertRaisesRegex(RuntimeError, "model unavailable"):
            self.agent.run_one_step(
                "task123", prepare_step=prepare,
                build_prompt=Mock(return_value="prompt"), execute=execute,
                verify_evidence=Mock(),
            )

        self.store.finish_step_attempt.assert_called_once()
        self.assertEqual(self.store.finish_step_attempt.call_args.args[3], "failed")
        self.store.record_step_result.assert_not_called()
        execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
