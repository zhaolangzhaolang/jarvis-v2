"""Persistence tests for the SQLite conversation memory."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.memory import Memory


class MemoryPersistenceTests(unittest.TestCase):
    def test_jarvis_home_environment_variable_controls_persistent_data_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "custom-jarvis-home"
            with patch.dict(os.environ, {"JARVIS_HOME": str(data_dir)}):
                memory = Memory()
                memory.add("user", "custom data directory")
                reopened = Memory()

            self.assertEqual(memory.path, data_dir / "memory.sqlite3")
            self.assertTrue(memory.path.is_file())
            self.assertEqual(
                reopened.recent(),
                [{"role": "user", "content": "custom data directory"}],
            )

    def test_messages_survive_reopening_the_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "nested" / "memory.sqlite3"
            memory = Memory(str(database))
            memory.add("user", "记住这个目标")
            memory.add("assistant", "已经保存")

            reopened = Memory(str(database))

            self.assertEqual(
                reopened.recent(),
                [
                    {"role": "user", "content": "记住这个目标"},
                    {"role": "assistant", "content": "已经保存"},
                ],
            )

    def test_durable_facts_survive_restart_and_update_by_key(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("project_goal", "Build a private evolving assistant")
            memory.remember_fact("project_goal", "Finish the Windows brain first")

            reopened = Memory(database)
            facts = reopened.search_facts("Windows")

            self.assertEqual(len(facts), 1)
            self.assertEqual(facts[0]["key"], "project_goal")
            self.assertEqual(facts[0]["content"], "Finish the Windows brain first")

    def test_durable_fact_validation_rejects_empty_and_oversized_values(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for key, content in (("", "value"), ("x" * 81, "value"), ("valid", ""), ("valid", "x" * 1001)):
                with self.subTest(key=key, content_length=len(content)):
                    with self.assertRaises(ValueError):
                        memory.remember_fact(key, content)
            with self.assertRaises(ValueError):
                memory.search_facts("   ")

    def test_recent_returns_only_the_newest_twenty_messages_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for index in range(25):
                memory.add("user", f"message-{index}")

            recent = memory.recent()

            self.assertEqual(len(recent), 20)
            self.assertEqual(recent[0]["content"], "message-5")
            self.assertEqual(recent[-1]["content"], "message-24")


    def test_search_finds_older_messages_after_they_leave_recent_context(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "请记住项目代号 Phoenix")
            for index in range(25):
                memory.add("assistant", f"普通对话 {index}")

            reopened = Memory(str(Path(directory) / "memory.sqlite3"))

            self.assertEqual(
                reopened.search("Phoenix"),
                [{
                    "role": "user",
                    "content": "请记住项目代号 Phoenix",
                    "created_at": reopened.search("Phoenix")[0]["created_at"],
                }],
            )

    def test_search_returns_matching_messages_in_conversation_order(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "Jarvis should remember this")
            memory.add("assistant", "I will remember Jarvis")
            memory.add("user", "unrelated message")

            results = memory.search("jarvis")

            self.assertEqual([item["role"] for item in results], ["user", "assistant"])

    def test_search_rejects_empty_or_invalid_queries_and_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for query in ("", "   ", "x" * 201, None):
                with self.subTest(query=query):
                    with self.assertRaises(ValueError):
                        memory.search(query)
            for limit in (0, 21, 1.5, "5", True):
                with self.subTest(limit=limit):
                    with self.assertRaises(ValueError):
                        memory.search("memory", limit)

    def test_recent_context_respects_message_and_character_budgets(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "older message")
            memory.add("assistant", "older answer")
            memory.add("user", "x" * 80)
            memory.add("assistant", "latest answer")

            context = memory.recent_context(max_messages=3, max_chars=140)

            self.assertEqual([item["content"] for item in context], ["older answer", "x" * 80, "latest answer"])
            self.assertLessEqual(sum(len(item["content"]) + len(item["role"]) + 4 for item in context), 140)

    def test_recent_context_keeps_tail_of_one_oversized_latest_message(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "x" * 500)

            context = memory.recent_context(max_chars=100)

            self.assertEqual(len(context), 1)
            self.assertTrue(context[0]["content"].startswith("[较早内容已省略]"))
            self.assertLessEqual(len(context[0]["content"]) + len(context[0]["role"]) + 4, 100)

    def test_recent_context_rejects_invalid_budgets(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for args in ((0, 12000), (101, 12000), (20, 99), (20, 100001), (True, 12000), (20, True)):
                with self.subTest(args=args):
                    with self.assertRaises(ValueError):
                        memory.recent_context(*args)

    def test_recent_accepts_zero_and_rejects_invalid_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "one message")

            self.assertEqual(memory.recent(0), [])
            for invalid in (-1, 101, 1.5, "20", True):
                with self.subTest(limit=invalid):
                    with self.assertRaises(ValueError):
                        memory.recent(invalid)


    def test_fact_history_preserves_changed_versions_but_not_identical_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Start with mobile", category="goal")
            memory.remember_fact("project_goal", "Start with Windows", category="goal")
            memory.remember_fact("project_goal", "Start with Windows", category="goal")

            history = memory.fact_history("project_goal")

            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["content"], "Start with mobile")
            self.assertEqual(history[0]["category"], "goal")
            self.assertTrue(history[0]["updated_at"])
            self.assertTrue(history[0]["archived_at"])
            self.assertEqual(memory.get_fact("project_goal")["content"], "Start with Windows")
            self.assertEqual(memory.fact_history("missing"), [])
            with self.assertRaises(ValueError):
                memory.fact_history("")

    def test_get_fact_returns_exact_fact_and_missing_key(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Finish Windows brain", category="goal")

            fact = memory.get_fact("project_goal")

            self.assertEqual(fact["key"], "project_goal")
            self.assertEqual(fact["content"], "Finish Windows brain")
            self.assertEqual(fact["category"], "goal")
            self.assertTrue(fact["updated_at"])
            self.assertIsNone(memory.get_fact("missing"))
            for invalid in ("", " " * 2, "x" * 81, None):
                with self.subTest(key=invalid):
                    with self.assertRaises(ValueError):
                        memory.get_fact(invalid)


    def test_list_facts_returns_saved_facts_and_validates_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal", "Build the Windows brain")
            memory.remember_fact("preference", "Keep the first version practical")

            facts = memory.list_facts()

            self.assertEqual({item["key"] for item in facts}, {"goal", "preference"})
            self.assertTrue(all(item["updated_at"] for item in facts))
            for invalid in (0, 101, 1.5, "20", True):
                with self.subTest(limit=invalid):
                    with self.assertRaises(ValueError):
                        memory.list_facts(invalid)


    def test_list_facts_filters_by_category(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal_one", "Finish Windows brain", category="goal")
            memory.remember_fact("pref_one", "Prefer simple setup", category="preference")

            facts = memory.list_facts(category="goal")

            self.assertEqual([item["key"] for item in facts], ["goal_one"])
            with self.assertRaises(ValueError):
                memory.list_facts(category="unknown")


    def test_fact_categories_filter_search_and_update(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal", "Finish Windows brain", category="goal")
            memory.remember_fact("preference", "Prefer simple Windows setup", category="preference")

            goals = memory.search_facts("Windows", category="goal")
            self.assertEqual([item["key"] for item in goals], ["goal"])
            self.assertEqual(goals[0]["category"], "goal")

            memory.remember_fact("goal", "Finish Windows brain before mobile", category="experience")
            updated = memory.search_facts("mobile")
            self.assertEqual(updated[0]["category"], "experience")
            with self.assertRaises(ValueError):
                memory.remember_fact("bad", "invalid category", category="unknown")
            with self.assertRaises(ValueError):
                memory.search_facts("Windows", category="unknown")

    def test_compare_facts_flags_different_values_in_same_category(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("work_mode", "Use Windows", category="preference")
            memory.remember_fact("work_mode_old", "Use Ubuntu", category="preference")

            result = memory.compare_facts("work_mode", "work_mode_old")

            self.assertTrue(result["potential_conflict"])
            self.assertEqual(result["first"]["content"], "Use Windows")
            self.assertEqual(result["second"]["content"], "Use Ubuntu")
            self.assertEqual(result["missing"], [])

    def test_compare_facts_does_not_flag_different_categories_or_missing_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal", "Finish Windows brain", category="goal")
            memory.remember_fact("preference", "Prefer Windows", category="preference")

            result = memory.compare_facts("goal", "preference")
            missing = memory.compare_facts("goal", "not_found")

            self.assertFalse(result["potential_conflict"])
            self.assertEqual(missing["missing"], ["not_found"])
            self.assertFalse(missing["potential_conflict"])

    def test_compare_facts_ignores_unrelated_keys_in_same_category(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("work_mode", "Use Windows", category="preference")
            memory.remember_fact("food_choice", "Prefer noodles", category="preference")

            result = memory.compare_facts("work_mode", "food_choice")

            self.assertFalse(result["same_topic"])
            self.assertTrue(result["same_category"])
            self.assertFalse(result["potential_conflict"])

    def test_fact_review_groups_duplicates_and_same_topic_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Finish Windows brain", category="goal")
            memory.remember_fact("project_goal_copy", " finish   windows BRAIN ", category="goal")
            memory.remember_fact("project_goal_next", "Build Windows launcher", category="goal")
            memory.remember_fact("food_choice", "Prefer noodles", category="goal")

            review = memory.fact_review()

            self.assertEqual(review[0]["kind"], "duplicate")
            conflict_pairs = [
                {fact["key"] for fact in item["facts"]}
                for item in review if item["kind"] == "potential_conflict"
            ]
            self.assertIn({"project_goal", "project_goal_next"}, conflict_pairs)
            self.assertFalse(any("food_choice" in pair for pair in conflict_pairs))
            self.assertEqual(memory.get_fact("project_goal")["content"], "Finish Windows brain")

    def test_owner_conflict_decision_matches_only_exact_current_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("windows_project_goal", "Build Windows brain", "goal")
            memory.remember_fact("windows_project_goal_old", "Build Ubuntu brain", "goal")
            candidate = next(
                item for item in memory.fact_review()
                if item["kind"] == "potential_conflict"
            )
            decision = memory.record_fact_review_decision(
                candidate["candidate_id"], "keep", "Both entries describe distinct phases"
            )
            self.assertEqual(decision["status"], "keep")
            self.assertEqual(
                memory.fact_conflict_decision(
                    "windows_project_goal", "windows_project_goal_old"
                )["candidate_id"],
                candidate["candidate_id"],
            )
            memory.remember_fact(
                "windows_project_goal_old", "Build a cross-platform brain", "goal"
            )
            self.assertIsNone(
                memory.fact_conflict_decision(
                    "windows_project_goal", "windows_project_goal_old"
                )
            )

    def test_fact_update_requires_approval_and_archives_previous_version(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Start mobile", category="goal")

            proposal = memory.prepare_fact_update(
                "project_goal", "Finish Windows brain", "goal"
            )
            self.assertEqual(memory.get_fact("project_goal")["content"], "Start mobile")
            self.assertEqual(proposal["current"]["content"], "Start mobile")
            self.assertEqual(proposal["proposed"]["content"], "Finish Windows brain")

            result = memory.approve_fact_update(proposal["approval_id"])

            self.assertEqual(result["status"], "updated")
            self.assertEqual(memory.get_fact("project_goal")["content"], "Finish Windows brain")
            history = memory.fact_history("project_goal")
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["content"], "Start mobile")
            self.assertEqual(memory.approve_fact_update(proposal["approval_id"])["status"], "invalid_or_used")

    def test_fact_update_rejects_stale_approval_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Start mobile", category="goal")
            proposal = memory.prepare_fact_update("project_goal", "Finish Windows", "goal")
            memory.remember_fact("project_goal", "Owner changed this meanwhile", category="goal")

            result = memory.approve_fact_update(proposal["approval_id"])

            self.assertEqual(result["status"], "stale")
            self.assertEqual(memory.get_fact("project_goal")["content"], "Owner changed this meanwhile")

    def test_fact_create_is_only_persisted_after_owner_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            proposal = memory.prepare_fact_create("windows_first", "Finish Windows brain", "goal")

            self.assertIsNone(memory.get_fact("windows_first"))
            self.assertEqual(proposal["current"], None)
            self.assertEqual(proposal["proposed"]["content"], "Finish Windows brain")

            result = memory.approve_fact_update(proposal["approval_id"])
            self.assertEqual(result["status"], "created")
            self.assertEqual(memory.get_fact("windows_first")["content"], "Finish Windows brain")
            self.assertEqual(memory.approve_fact_update(proposal["approval_id"])["status"], "invalid_or_used")

    def test_fact_create_approval_expires_if_key_is_created_in_meantime(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            proposal = memory.prepare_fact_create("windows_first", "Finish Windows brain", "goal")
            memory.remember_fact("windows_first", "Owner saved a different value", "goal")

            result = memory.approve_fact_update(proposal["approval_id"])
            self.assertEqual(result["status"], "stale")
            self.assertEqual(memory.get_fact("windows_first")["content"], "Owner saved a different value")

    def test_fact_create_rejects_existing_key_and_invalid_category(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("windows_first", "Finish Windows brain", "goal")
            with self.assertRaisesRegex(ValueError, "already exists"):
                memory.prepare_fact_create("windows_first", "Another value", "goal")
            with self.assertRaisesRegex(ValueError, "unsupported"):
                memory.prepare_fact_create("new_key", "Another value", "unknown")

    def test_pending_fact_approvals_survive_memory_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("project_goal", "Start mobile", category="goal")
            update_proposal = memory.prepare_fact_update(
                "project_goal", "Finish Windows brain", "goal"
            )
            create_proposal = memory.prepare_fact_create(
                "windows_first", "Windows is primary", "preference"
            )

            reopened = Memory(database)
            pending = reopened.pending_fact_approvals()
            self.assertEqual(len(pending), 2)
            self.assertEqual(
                {item["approval_id"] for item in pending},
                {update_proposal["approval_id"], create_proposal["approval_id"]},
            )
            self.assertIsNone(reopened.get_fact("windows_first"))
            self.assertEqual(
                reopened.approve_fact_update(update_proposal["approval_id"])["status"],
                "updated",
            )
            self.assertEqual(
                reopened.approve_fact_update(create_proposal["approval_id"])["status"],
                "created",
            )
            self.assertEqual(reopened.pending_fact_approvals(), [])
            self.assertEqual(reopened.get_fact("project_goal")["content"], "Finish Windows brain")
            self.assertEqual(reopened.get_fact("windows_first")["content"], "Windows is primary")

    def test_stale_fact_review_uses_owner_review_timestamp_without_changing_fact(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("old_policy", "Use the previous deployment process", "preference")
            with memory._connection() as db:
                db.execute(
                    "UPDATE facts SET updated_at = '2020-01-01 00:00:00' WHERE key = ?",
                    ("old_policy",),
                )

            stale = memory.stale_facts(days=180)
            self.assertEqual([item["key"] for item in stale], ["old_policy"])
            original = memory.get_fact("old_policy")
            self.assertEqual(original["review_status"], "unreviewed")

            reviewed = memory.review_fact_freshness(
                "old_policy", "verified_current", "Owner rechecked this policy"
            )
            self.assertEqual(reviewed["status"], "verified_current")
            self.assertEqual(memory.stale_facts(days=180), [])
            current = memory.get_fact("old_policy")
            self.assertEqual(current["content"], original["content"])
            self.assertEqual(current["updated_at"], original["updated_at"])
            self.assertEqual(current["review_status"], "verified_current")
            self.assertTrue(current["reviewed_at"])

            reopened = Memory(database)
            self.assertEqual(reopened.stale_facts(days=180), [])
            self.assertEqual(
                reopened.get_fact("old_policy")["review_status"], "verified_current"
            )

    def test_owner_flagged_fact_remains_in_immediate_stale_review_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("policy", "Policy needs checking")
            memory.review_fact_freshness("policy", "needs_update", "Owner requested correction")
            records = memory.stale_facts(days=180)
            self.assertEqual([item["key"] for item in records], ["policy"])
            self.assertEqual(records[0]["review_status"], "needs_update")

    def test_freshness_review_requires_an_active_fact_and_valid_status(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            with self.assertRaises(ValueError):
                memory.review_fact_freshness("missing", "verified_current")
            memory.remember_fact("policy", "Current policy")
            memory.revoke_fact("policy", "No longer active")
            with self.assertRaises(ValueError):
                memory.review_fact_freshness("policy", "verified_current")
            with self.assertRaises(ValueError):
                memory.review_fact_freshness("policy", "maybe")

    def test_revoked_facts_are_hidden_from_retrieval_and_can_be_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("windows_goal", "Build the Windows Jarvis brain", "goal")
            memory.remember_fact("other_goal", "Build a different capability", "goal")

            revoked = memory.revoke_fact("windows_goal", "This goal is no longer current")
            self.assertEqual(revoked["status"], "revoked")
            self.assertIsNone(memory.get_fact("windows_goal"))
            self.assertEqual(memory.search_facts("Windows"), [])
            self.assertNotIn("windows_goal", {item["key"] for item in memory.list_facts()})
            self.assertEqual(memory.list_revoked_facts()[0]["reason"], "This goal is no longer current")

            reopened = Memory(database)
            self.assertIsNone(reopened.get_fact("windows_goal"))
            events = reopened.fact_lifecycle_history("windows_goal")
            self.assertEqual(events[0]["action"], "revoked")
            self.assertEqual(events[0]["reason"], "This goal is no longer current")

            restored = reopened.restore_fact("windows_goal")
            self.assertEqual(restored["status"], "restored")
            self.assertEqual(
                reopened.get_fact("windows_goal")["content"],
                "Build the Windows Jarvis brain",
            )
            self.assertEqual(
                [item["action"] for item in reopened.fact_lifecycle_history("windows_goal")],
                ["restored", "revoked"],
            )

    def test_revoking_unknown_or_already_revoked_fact_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            with self.assertRaises(ValueError):
                memory.revoke_fact("missing", "not needed")
            memory.remember_fact("valid", "A saved fact")
            memory.revoke_fact("valid", "obsolete")
            with self.assertRaises(ValueError):
                memory.revoke_fact("valid", "duplicate revoke")
            with self.assertRaises(ValueError):
                memory.restore_fact("missing")

    def test_fact_timeline_unifies_versions_approvals_reviews_and_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("windows_project_goal", "Build Ubuntu brain", "goal")
            proposal = memory.prepare_fact_update(
                "windows_project_goal", "Build Windows brain", "goal"
            )
            self.assertEqual(memory.approve_fact_update(proposal["approval_id"])["status"], "updated")
            memory.review_fact_freshness(
                "windows_project_goal", "verified_current", "Owner rechecked"
            )
            memory.remember_fact(
                "windows_project_goal_old", "Build cross-platform brain", "goal"
            )
            candidate = next(
                item for item in memory.fact_review()
                if item["kind"] == "potential_conflict"
                and any(fact["key"] == "windows_project_goal" for fact in item["facts"])
            )
            memory.record_fact_review_decision(
                candidate["candidate_id"], "keep", "Separate roadmap milestones"
            )
            memory.revoke_fact("windows_project_goal", "Superseded")
            memory.restore_fact("windows_project_goal")

            reopened = Memory(database)
            timeline = reopened.fact_timeline("windows_project_goal")
            event_types = {item["event"] for item in timeline}
            self.assertTrue({
                "current_fact", "archived_version", "owner_approval",
                "freshness_review", "conflict_review", "fact_revoked", "fact_restored",
            }.issubset(event_types))
            self.assertIn("Build Windows brain", {
                item.get("content") for item in timeline
            })
            self.assertIn("Build Ubuntu brain", {
                item.get("content") for item in timeline
            })
            self.assertEqual(
                timeline,
                sorted(timeline, key=lambda item: item.get("occurred_at", ""), reverse=True),
            )

    def test_fact_approval_history_persists_created_updated_and_stale_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("project_goal", "Start mobile", category="goal")

            update_proposal = memory.prepare_fact_update(
                "project_goal", "Finish Windows brain", "goal"
            )
            updated = memory.approve_fact_update(update_proposal["approval_id"])
            self.assertEqual(updated["status"], "updated")

            create_proposal = memory.prepare_fact_create(
                "windows_first", "Windows is primary", "preference"
            )
            created = memory.approve_fact_update(create_proposal["approval_id"])
            self.assertEqual(created["status"], "created")

            stale_proposal = memory.prepare_fact_create(
                "stale_key", "Proposed value", "other"
            )
            memory.remember_fact("stale_key", "Owner saved another value")
            stale = memory.approve_fact_update(stale_proposal["approval_id"])
            self.assertEqual(stale["status"], "stale")

            reopened = Memory(database)
            history = reopened.fact_approval_history()
            self.assertEqual(
                {item["outcome"] for item in history},
                {"created", "updated", "stale"},
            )
            self.assertEqual(len(history), 3)
            self.assertEqual(
                {item["approval_id"] for item in history},
                {
                    update_proposal["approval_id"],
                    create_proposal["approval_id"],
                    stale_proposal["approval_id"],
                },
            )
            self.assertEqual(reopened.fact_approval_history(1)[0]["outcome"], "stale")
            self.assertEqual(reopened.fact_history("project_goal")[0]["content"], "Start mobile")

    def test_fact_update_only_targets_existing_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            with self.assertRaises(ValueError):
                memory.prepare_fact_update("missing", "new value")

    def test_fact_review_decisions_hide_handled_candidates_and_persist(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Finish Windows", category="goal")
            memory.remember_fact("project_goal_old", "Start mobile", category="goal")
            candidate = memory.fact_review()[0]
            decision = memory.record_fact_review_decision(candidate["candidate_id"], "keep", "两条都保留")
            self.assertEqual(decision["status"], "keep")
            self.assertEqual(memory.fact_review(), [])
            self.assertEqual(memory.fact_review_decisions()[0]["note"], "两条都保留")
            self.assertEqual(memory.get_fact("project_goal")["content"], "Finish Windows")

    def test_fact_review_candidate_snapshot_survives_fact_correction_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            memory.remember_fact("project_goal", "Start mobile", category="goal")
            memory.remember_fact("project_goal_old", "Use Ubuntu", category="goal")
            candidate = memory.fact_review()[0]
            proposal = memory.prepare_fact_update("project_goal", "Finish Windows brain", "goal")
            self.assertEqual(memory.approve_fact_update(proposal["approval_id"])["status"], "updated")

            reopened = Memory(database)
            decision = reopened.record_fact_review_decision(candidate["candidate_id"], "corrected")

            self.assertEqual(decision["status"], "corrected")
            self.assertEqual(reopened.fact_review_decisions()[0]["candidate_id"], candidate["candidate_id"])
            refreshed_candidates = reopened.fact_review()
            self.assertEqual(len(refreshed_candidates), 1)
            self.assertNotEqual(refreshed_candidates[0]["candidate_id"], candidate["candidate_id"])

    def test_fact_review_corrected_requires_a_real_fact_change(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Finish Windows", category="goal")
            memory.remember_fact("project_goal_old", "Start mobile", category="goal")
            candidate = memory.fact_review()[0]

            with self.assertRaisesRegex(ValueError, "facts are unchanged"):
                memory.record_fact_review_decision(candidate["candidate_id"], "corrected")

    def test_fact_review_decision_rejects_invalid_id_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            with self.assertRaises(ValueError):
                memory.record_fact_review_decision("000000000000", "ignore")
            with self.assertRaises(ValueError):
                memory.record_fact_review_decision("000000000000", "delete")

    def test_fact_review_validates_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            with self.assertRaises(ValueError):
                memory.fact_review(0)

    def test_find_fact_duplicates_groups_case_and_whitespace_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal_a", "Finish the Windows brain", category="goal")
            memory.remember_fact("goal_b", "  FINISH   the Windows brain  ", category="goal")
            memory.remember_fact("pref", "Prefer simple setup", category="preference")

            groups = memory.find_fact_duplicates()

            self.assertEqual(len(groups), 1)
            self.assertEqual({fact["key"] for fact in groups[0]}, {"goal_a", "goal_b"})
            self.assertEqual(memory.get_fact("goal_a")["content"], "Finish the Windows brain")
            self.assertEqual(memory.get_fact("goal_b")["content"], "FINISH   the Windows brain")

    def test_find_fact_duplicates_returns_empty_when_no_duplicate_content(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal", "Finish the Windows brain")
            memory.remember_fact("preference", "Prefer simple setup")

            self.assertEqual(memory.find_fact_duplicates(), [])

    def test_fact_stats_counts_current_categories_and_archived_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("goal", "Build Windows brain", category="goal")
            memory.remember_fact("preference", "Keep setup simple", category="preference")
            memory.remember_fact("goal", "Finish Windows brain first", category="goal")

            stats = memory.fact_stats()

            self.assertEqual(stats["total"], 2)
            self.assertEqual(stats["goal"], 1)
            self.assertEqual(stats["preference"], 1)
            self.assertEqual(stats["experience"], 0)
            self.assertEqual(stats["person"], 0)
            self.assertEqual(stats["other"], 0)
            self.assertEqual(stats["history_total"], 1)

    def test_existing_facts_database_is_migrated_without_losing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite3"
            import sqlite3
            db = sqlite3.connect(database)
            try:
                db.execute("""CREATE TABLE facts (
                    key TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                db.execute("INSERT INTO facts(key, content) VALUES (?, ?)", ("legacy_goal", "Keep old fact"))
                db.commit()
            finally:
                db.close()

            memory = Memory(str(database))
            facts = memory.search_facts("legacy_goal")

            self.assertEqual(len(facts), 1)
            self.assertEqual(facts[0]["content"], "Keep old fact")
            self.assertEqual(facts[0]["category"], "other")



    def test_related_facts_returns_explainable_read_only_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Build the Windows Jarvis brain", category="goal")
            memory.remember_fact("windows_setup", "Install Jarvis brain on Windows", category="goal")
            memory.remember_fact("food_choice", "Prefer noodles", category="preference")

            related = memory.related_facts("project_goal")

            self.assertEqual([item["key"] for item in related], ["windows_setup"])
            self.assertEqual(related[0]["relation"], "same_category_topic")
            self.assertIn("windows", related[0]["shared_content_terms"])
            self.assertEqual(memory.get_fact("project_goal")["content"], "Build the Windows Jarvis brain")

    def test_related_facts_returns_empty_for_missing_or_unrelated_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.remember_fact("project_goal", "Build Jarvis", category="goal")
            memory.remember_fact("food_choice", "Prefer noodles", category="preference")

            self.assertEqual(memory.related_facts("missing"), [])
            self.assertEqual(memory.related_facts("project_goal"), [])
            with self.assertRaises(ValueError):
                memory.related_facts("project_goal", limit=0)

    def test_pending_fact_approval_can_be_rejected_and_persists_history(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            proposal = memory.prepare_fact_create("discarded_fact", "Do not retain", "other")
            reopened = Memory(database)
            result = reopened.reject_fact_approval(proposal["approval_id"])
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(reopened.pending_fact_approvals(), [])
            self.assertIsNone(reopened.get_fact("discarded_fact"))
            with reopened._connection() as db:
                row = db.execute(
                    "SELECT approval_id, key, content FROM fact_rejection_history"
                ).fetchone()
            self.assertEqual(row, (proposal["approval_id"], "discarded_fact", "Do not retain"))
            self.assertEqual(
                reopened.reject_fact_approval(proposal["approval_id"])["status"],
                "invalid_or_used",
            )


    def test_fact_approval_history_includes_rejections_after_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "memory.sqlite3")
            memory = Memory(database)
            accepted = memory.prepare_fact_create("accepted_fact", "Keep this", "other")
            memory.approve_fact_update(accepted["approval_id"])
            rejected = memory.prepare_fact_create("rejected_fact", "Discard this", "other")
            memory.reject_fact_approval(rejected["approval_id"])
            history = Memory(database).fact_approval_history()
            outcomes = {item["approval_id"]: item["outcome"] for item in history}
            self.assertEqual(outcomes[accepted["approval_id"]], "created")
            self.assertEqual(outcomes[rejected["approval_id"]], "rejected")
            rejected_item = next(item for item in history if item["approval_id"] == rejected["approval_id"])
            self.assertEqual(rejected_item["operation"], "reject")
            self.assertEqual(rejected_item["key"], "rejected_fact")


if __name__ == "__main__":
    unittest.main()
