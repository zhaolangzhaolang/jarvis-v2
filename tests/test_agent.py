import unittest
from unittest.mock import Mock

from jarvis_v2.agent import AgentOrchestrator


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
        self.store.record_step_verification.return_value = self.store.finish_step_attempt.return_value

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
        self.store.record_step_result.assert_called_once_with("task123", 1, "已检查当前步骤")
        self.store.finish_step_attempt.assert_called_once()
        self.assertEqual(result["status"], "reported")
        self.assertEqual(result["step"]["status"], "in_progress")
        self.assertEqual(result["attempt"]["status"], "reported")
        self.store.record_step_verification.assert_called_once_with(
            "task123", 1, "attempt123", result["verification"]
        )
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


    def test_unexpected_verifier_error_is_persisted_as_needs_review(self):
        prepared = {"status": "ready", "task": self.task, "step": self.step}
        verifier = Mock(side_effect=RuntimeError("verifier backend unavailable"))
        result = self.agent.run_one_step(
            "task123", prepare_step=Mock(return_value=prepared),
            build_prompt=Mock(return_value="prompt"),
            execute=Mock(return_value="done"),
            verify_evidence=verifier,
        )
        self.assertEqual(result["verification"]["status"], "needs_review")
        self.assertFalse(result["verification"]["ready_for_owner_review"])
        self.store.record_step_verification.assert_called_once_with(
            "task123", 1, "attempt123", result["verification"]
        )
        self.store.finish_step_attempt.assert_called_once()
        self.assertEqual(self.store.finish_step_attempt.call_args.args[3], "reported")


if __name__ == "__main__":
    unittest.main()
