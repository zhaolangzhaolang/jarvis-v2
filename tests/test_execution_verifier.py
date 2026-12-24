import unittest

from jarvis_v2.execution_verifier import verify_execution_evidence


class TestExecutionEvidenceVerifier(unittest.TestCase):
    def test_passed_test_report_requires_zero_exit_and_within_five_minutes(self):
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "run_tests",
                    "status": "success",
                    "result_evidence": {
                        "kind": "test_report",
                        "result_status": "passed",
                        "target": "all",
                        "exit_code": 0,
                        "duration_seconds": 299.9,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(result["goal_completed"])

    def test_newer_failed_test_report_supersedes_earlier_pass_for_same_target(self):
        def report(status, exit_code, duration):
            return {
                "tool_name": "run_tests",
                "status": "success",
                "result_evidence": {
                    "kind": "test_report", "result_status": status,
                    "target": "all", "exit_code": exit_code,
                    "duration_seconds": duration,
                },
            }

        result = verify_execution_evidence({
            "required_evidence": ["test_report"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    report("passed", 0, 10),
                    report("failed", 1, 12),
                ],
            }],
        })
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["ready_for_owner_review"])
        self.assertFalse(any(
            item["type"] == "test_report"
            for item in result["verified_checks"]
        ))

    def test_latest_pass_clears_issue_from_older_failed_report_for_same_target(self):
        def report(status, exit_code):
            return {
                "tool_name": "run_tests",
                "status": "success",
                "result_evidence": {
                    "kind": "test_report", "result_status": status,
                    "target": "all", "exit_code": exit_code,
                    "duration_seconds": 10,
                },
            }

        result = verify_execution_evidence({
            "required_evidence": ["test_report"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    report("passed", 0),
                    report("failed", 1),
                    report("passed", 0),
                ],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(any("测试报告显示失败" in issue for issue in result["issues"]))

    def test_test_timeout_never_counts_as_verified(self):
        for status, duration in (("timeout", 301), ("passed", 301), ("failed", 2)):
            with self.subTest(status=status, duration=duration):
                result = verify_execution_evidence({
                    "execution_attempts": [{
                        "status": "reported",
                        "tool_events": [{
                            "status": "success",
                            "result_evidence": {
                                "kind": "test_report",
                                "result_status": status,
                                "exit_code": 1 if status == "failed" else 0,
                                "duration_seconds": duration,
                            },
                        }],
                    }],
                })
                self.assertEqual(result["status"], "needs_review")
                self.assertFalse(result["goal_completed"])

    def test_public_webpage_read_is_verified_with_source_provenance(self):
        result = verify_execution_evidence({
            "required_evidence": ["webpage_read"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "read_webpage",
                    "status": "success",
                    "result_evidence": {
                        "kind": "webpage_read",
                        "result_status": "read",
                        "url": "https://example.com/research",
                        "final_url": "https://example.com/research",
                        "title": "Public source",
                        "content_chars": 3200,
                        "link_count": 5,
                        "content_truncated": False,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(result["goal_completed"])
        self.assertEqual(result["verified_checks"][0]["type"], "webpage_read")
        self.assertEqual(result["verified_checks"][0]["url"], "https://example.com/research")

    def test_webpage_read_requires_valid_source_and_expected_tool(self):
        base_event = {
            "tool_name": "read_webpage",
            "status": "success",
            "result_evidence": {
                "kind": "webpage_read",
                "result_status": "read",
                "url": "https://example.com/source",
                "content_chars": 100,
                "content_truncated": False,
            },
        }
        for event in (
            {**base_event, "tool_name": "untrusted_tool"},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "url": "file:///etc/passwd"}},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "url": "https://user:pass@example.com/"}},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "url": "https://example.com/source?token=secret"}},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "url": "http://127.0.0.1/private"}},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "url": "http://localhost/private"}},
            {**base_event, "result_evidence": {**base_event["result_evidence"], "content_chars": True}},
        ):
            with self.subTest(event=event):
                result = verify_execution_evidence({
                    "required_evidence": ["webpage_read"],
                    "execution_attempts": [{"status": "reported", "tool_events": [event]}],
                })
                self.assertEqual(result["status"], "needs_review")
                self.assertFalse(result["ready_for_owner_review"])

    def test_truncated_webpage_read_is_visible_as_owner_review_warning(self):
        result = verify_execution_evidence({
            "required_evidence": ["webpage_read"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "read_webpage", "status": "success",
                    "result_evidence": {
                        "kind": "webpage_read", "result_status": "read",
                        "url": "https://example.com/source",
                        "content_chars": 12000, "content_truncated": True,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertTrue(any("正文被截断" in issue for issue in result["issues"]))

    def test_required_file_batch_needs_complete_latest_approved_hash_match(self):
        digest = "c" * 64
        step = {
            "required_evidence": ["file_batch"],
            "execution_attempts": [{"status": "reported", "tool_events": []}],
            "owner_approved_repair_batches": [{
                "approval_id": "approval-1",
                "batch_id": "batch-1",
                "status": "verified",
                "files": [{
                    "path": "reports/final.md",
                    "proposed_sha256": digest,
                    "write_status": "written",
                }],
                "latest_verification": {
                    "status": "matched",
                    "batch_status": "verified",
                    "file_count": 1,
                    "verified_at": "2026-12-24T04:00:00+00:00",
                    "read_only": True,
                    "task_completion_authorized": False,
                    "files": [{
                        "path": "reports/final.md",
                        "expected_sha256": digest,
                        "current_sha256": digest,
                        "status": "matched",
                    }],
                },
                "verification_history": [{
                    "status": "matched",
                    "batch_status": "verified",
                    "file_count": 1,
                    "verified_at": "2026-12-24T04:00:00+00:00",
                    "read_only": True,
                    "task_completion_authorized": False,
                    "files": [{
                        "path": "reports/final.md",
                        "expected_sha256": digest,
                        "current_sha256": digest,
                        "status": "matched",
                    }],
                }],
            }],
        }
        result = verify_execution_evidence(step)
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(result["goal_completed"])
        check = next(item for item in result["verified_checks"] if item["type"] == "file_batch")
        self.assertEqual(check["batch_id"], "batch-1")
        self.assertNotIn("approval-1", str(result))
        self.assertEqual(check["file_count"], 1)
        self.assertIn("历史证据", check["message"])

    def test_file_batch_requirement_rejects_stale_or_incomplete_verification(self):
        digest = "d" * 64
        valid_batch = {
            "approval_id": "approval-2", "batch_id": "batch-2", "status": "verified",
            "files": [{
                "path": "report.md", "proposed_sha256": digest, "write_status": "written",
            }],
            "latest_verification": {
                "status": "matched", "batch_status": "verified", "file_count": 1,
                "verified_at": "2026-12-24T04:00:00+00:00",
                "read_only": True, "task_completion_authorized": False,
                "files": [{
                    "path": "report.md", "expected_sha256": digest,
                    "current_sha256": digest, "status": "matched",
                }],
            },
            "verification_history": [{
                "status": "matched", "batch_status": "verified", "file_count": 1,
                "verified_at": "2026-12-24T04:00:00+00:00",
                "read_only": True, "task_completion_authorized": False,
                "files": [{
                    "path": "report.md", "expected_sha256": digest,
                    "current_sha256": digest, "status": "matched",
                }],
            }],
        }
        invalid_batches = []
        for mutate in (
            lambda b: b.update({"status": "verification_failed"}),
            lambda b: b["latest_verification"].update({"status": "mismatch"}),
            lambda b: b["latest_verification"].update({"read_only": False}),
            lambda b: b["latest_verification"].update({"task_completion_authorized": True}),
            lambda b: b["latest_verification"]["files"][0].update({"status": "changed"}),
            lambda b: b["latest_verification"]["files"][0].update({"current_sha256": "e" * 64}),
            lambda b: b["latest_verification"].update({"files": []}),
            lambda b: b["latest_verification"].update({"file_count": True}),
            lambda b: b["verification_history"].pop(),
        ):
            import copy
            candidate = copy.deepcopy(valid_batch)
            mutate(candidate)
            invalid_batches.append(candidate)
        for batch in invalid_batches:
            with self.subTest(batch=batch):
                result = verify_execution_evidence({
                    "required_evidence": ["file_batch"],
                    "execution_attempts": [{"status": "reported", "tool_events": []}],
                    "owner_approved_repair_batches": [batch],
                })
                self.assertEqual(result["status"], "needs_review")
                self.assertFalse(result["ready_for_owner_review"])
                self.assertFalse(result["goal_completed"])

    def test_required_file_content_needs_current_owner_criterion_batch_hash_and_tool_event(self):
        digest = "f" * 64
        verification = {
            "id": "content-check-1", "status": "matched",
            "path": "reports/final.md", "expectation_id": "expect-1",
            "batch_id": "batch-1", "current_sha256": digest,
            "verified_at": "2026-12-24T04:35:00+00:00",
            "owner_expectation_confirmed": True, "read_only": True,
            "task_completion_authorized": False,
        }
        batch_verification = {
            "status": "matched", "batch_status": "verified", "file_count": 1,
            "verified_at": "2026-12-24T04:34:00+00:00",
            "read_only": True, "task_completion_authorized": False,
            "files": [{
                "path": "reports/final.md", "expected_sha256": digest,
                "current_sha256": digest, "status": "matched",
            }],
        }
        step = {
            "required_evidence": ["file_content"],
            "file_content_expectation": {
                "id": "expect-1", "path": "reports/final.md",
                "text": "owner phrase", "source": "owner_cli_confirmation",
                "owner_confirmed": True,
            },
            "owner_approved_repair_batches": [{
                "approval_id": "approval-1", "batch_id": "batch-1", "status": "verified",
                "files": [{
                    "path": "reports/final.md", "proposed_sha256": digest,
                    "write_status": "written",
                }],
                "latest_verification": batch_verification,
                "verification_history": [batch_verification],
            }],
            "file_content_verifications": [verification],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "verify_file_content_expectation",
                    "status": "success",
                    "result_evidence": {
                        "kind": "file_content", "status": "matched",
                        "verification_id": "content-check-1",
                        "expectation_id": "expect-1", "batch_id": "batch-1",
                        "path": "reports/final.md", "sha256": digest, "read_only": True,
                    },
                }],
            }],
        }
        result = verify_execution_evidence(step)
        self.assertEqual(result["status"], "evidence_verified")
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(result["goal_completed"])
        check = next(item for item in result["verified_checks"] if item["type"] == "file_content")
        self.assertEqual(check["batch_id"], "batch-1")
        self.assertIn("字面文本", check["message"])

    def test_required_file_content_rejects_stale_or_unbound_checks(self):
        import copy
        digest = "9" * 64
        batch_verification = {
            "status": "matched", "batch_status": "verified", "file_count": 1,
            "verified_at": "2026-12-24T04:34:00+00:00",
            "read_only": True, "task_completion_authorized": False,
            "files": [{
                "path": "report.md", "expected_sha256": digest,
                "current_sha256": digest, "status": "matched",
            }],
        }
        base = {
            "required_evidence": ["file_content"],
            "file_content_expectation": {
                "id": "expect-1", "path": "report.md", "text": "phrase",
                "source": "owner_cli_confirmation", "owner_confirmed": True,
            },
            "owner_approved_repair_batches": [{
                "batch_id": "batch-1", "status": "verified",
                "files": [{
                    "path": "report.md", "proposed_sha256": digest,
                    "write_status": "written",
                }],
                "latest_verification": batch_verification,
                "verification_history": [batch_verification],
            }],
            "file_content_verifications": [{
                "id": "check-1", "status": "matched", "path": "report.md",
                "expectation_id": "expect-1", "batch_id": "batch-1",
                "current_sha256": digest, "verified_at": "2026-12-24T04:35:00+00:00",
                "owner_expectation_confirmed": True, "read_only": True,
                "task_completion_authorized": False,
            }],
            "execution_attempts": [{
                "status": "reported", "tool_events": [{
                    "tool_name": "verify_file_content_expectation", "status": "success",
                    "result_evidence": {
                        "kind": "file_content", "status": "matched",
                        "verification_id": "check-1", "expectation_id": "expect-1",
                        "batch_id": "batch-1", "path": "report.md", "sha256": digest, "read_only": True,
                    },
                }],
            }],
        }
        mutations = (
            lambda s: s["file_content_expectation"].update({"owner_confirmed": False}),
            lambda s: s["file_content_verifications"][-1].update({"status": "not_matched"}),
            lambda s: s["file_content_verifications"][-1].update({"task_completion_authorized": True}),
            lambda s: s["file_content_verifications"][-1].update({"current_sha256": "a" * 64}),
            lambda s: s["execution_attempts"][-1]["tool_events"].clear(),
            lambda s: s["execution_attempts"][-1]["tool_events"][0]["result_evidence"].update({"verification_id": "stale"}),
        )
        for mutate in mutations:
            candidate = copy.deepcopy(base)
            mutate(candidate)
            with self.subTest(candidate=candidate):
                result = verify_execution_evidence(candidate)
                self.assertEqual(result["status"], "needs_review")
                self.assertFalse(result["ready_for_owner_review"])
                self.assertFalse(any(item["type"] == "file_content" for item in result["verified_checks"]))

    def test_file_write_requires_later_matching_inspection(self):
        before, after = "a" * 64, "b" * 64
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    {
                        "tool_name": "write_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_write", "path": "src/app.py",
                            "before_sha256": before, "after_sha256": after,
                        },
                    },
                    {
                        "tool_name": "inspect_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_inspection", "path": "src/app.py",
                            "sha256": after,
                        },
                    },
                ],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertEqual(result["verified_checks"][0]["type"], "file_write")

    def test_inspection_of_earlier_write_does_not_verify_later_rewrite(self):
        first, latest = "b" * 64, "c" * 64
        result = verify_execution_evidence({
            "required_evidence": ["file_write"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    {
                        "tool_name": "write_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_write", "path": "src/app.py",
                            "before_sha256": "a" * 64, "after_sha256": first,
                        },
                    },
                    {
                        "tool_name": "inspect_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_inspection", "path": "src/app.py",
                            "sha256": first,
                        },
                    },
                    {
                        "tool_name": "write_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_write", "path": "src/app.py",
                            "before_sha256": first, "after_sha256": latest,
                        },
                    },
                ],
            }],
        })
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["ready_for_owner_review"])
        self.assertTrue(any("最近一次写入" in issue for issue in result["issues"]))

    def test_inspection_before_write_does_not_verify_write(self):
        before, after = "a" * 64, "b" * 64
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    {
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_inspection", "path": "src/app.py",
                            "sha256": after,
                        },
                    },
                    {
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_write", "path": "src/app.py",
                            "before_sha256": before, "after_sha256": after,
                        },
                    },
                ],
            }],
        })
        self.assertEqual(result["status"], "needs_review")

    def test_running_attempt_and_no_attempt_are_not_verified(self):
        self.assertEqual(
            verify_execution_evidence({"execution_attempts": []})["status"],
            "needs_review",
        )
        self.assertEqual(
            verify_execution_evidence({"execution_attempts": [{"status": "running"}]})["status"],
            "needs_review",
        )

    def test_preview_or_unrelated_success_does_not_verify_goal(self):
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "status": "success",
                    "result_evidence": {
                        "kind": "file_change_preview",
                        "result_status": "ready",
                        "path": "src/app.py",
                        "write_performed": False,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["goal_completed"])


    def test_extreme_test_duration_is_rejected_without_crashing(self):
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "run_tests",
                    "status": "success",
                    "result_evidence": {
                        "kind": "test_report", "result_status": "passed",
                        "target": "all", "exit_code": 0,
                        "duration_seconds": 10 ** 1000,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["ready_for_owner_review"])

    def test_boolean_exit_code_and_wrong_tool_name_are_rejected(self):
        base = {
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "run_tests",
                    "status": "success",
                    "result_evidence": {
                        "kind": "test_report",
                        "result_status": "passed",
                        "target": "all",
                        "exit_code": False,
                        "duration_seconds": 1.0,
                    },
                }],
            }],
        }
        self.assertEqual(verify_execution_evidence(base)["status"], "needs_review")
        base["execution_attempts"][0]["tool_events"][0]["result_evidence"]["exit_code"] = 0
        base["execution_attempts"][0]["tool_events"][0]["tool_name"] = "unrelated_tool"
        self.assertEqual(verify_execution_evidence(base)["status"], "needs_review")

    def test_empty_test_target_is_not_accepted(self):
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "run_tests",
                    "status": "success",
                    "result_evidence": {
                        "kind": "test_report",
                        "result_status": "passed",
                        "target": "",
                        "exit_code": 0,
                        "duration_seconds": 1.0,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "needs_review")

    def test_file_evidence_must_come_from_expected_tools(self):
        result = verify_execution_evidence({
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [
                    {
                        "tool_name": "untrusted",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_write", "path": "src/app.py",
                            "before_sha256": "a" * 64, "after_sha256": "b" * 64,
                        },
                    },
                    {
                        "tool_name": "inspect_file",
                        "status": "success",
                        "result_evidence": {
                            "kind": "file_inspection", "path": "src/app.py",
                            "sha256": "b" * 64,
                        },
                    },
                ],
            }],
        })
        self.assertEqual(result["status"], "needs_review")


    def test_all_explicit_evidence_requirements_must_be_satisfied(self):
        step = {
            "required_evidence": ["test_report", "file_write"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "run_tests",
                    "status": "success",
                    "result_evidence": {
                        "kind": "test_report", "result_status": "passed",
                        "target": "all", "exit_code": 0, "duration_seconds": 2,
                    },
                }],
            }],
        }
        partial = verify_execution_evidence(step)
        self.assertEqual(partial["status"], "needs_review")
        self.assertFalse(partial["ready_for_owner_review"])
        self.assertTrue(any("file_write" in issue for issue in partial["issues"]))

        step["execution_attempts"][0]["tool_events"].extend([
            {
                "tool_name": "write_file",
                "status": "success",
                "result_evidence": {
                    "kind": "file_write", "path": "src/app.py",
                    "before_sha256": "a" * 64, "after_sha256": "b" * 64,
                },
            },
            {
                "tool_name": "inspect_file",
                "status": "success",
                "result_evidence": {
                    "kind": "file_inspection", "path": "src/app.py",
                    "sha256": "b" * 64,
                },
            },
        ])
        complete = verify_execution_evidence(step)
        self.assertEqual(complete["status"], "evidence_verified")
        self.assertTrue(complete["ready_for_owner_review"])
        self.assertFalse(complete["goal_completed"])

    def test_missing_requirements_are_reported_without_any_attempt(self):
        result = verify_execution_evidence({
            "required_evidence": ["test_report", "file_write"],
            "execution_attempts": [],
        })
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["ready_for_owner_review"])
        self.assertTrue(any("test_report" in issue for issue in result["issues"]))
        self.assertTrue(any("file_write" in issue for issue in result["issues"]))

    def test_invalid_persisted_evidence_requirements_are_rejected(self):
        for required in (["unknown"], [{"unexpected": "object"}], [None], [1]):
            with self.subTest(required=required):
                with self.assertRaises(ValueError):
                    verify_execution_evidence({
                        "required_evidence": required,
                        "execution_attempts": [],
                    })


    def test_read_only_file_inspection_is_accepted_as_snapshot_evidence(self):
        result = verify_execution_evidence({
            "required_evidence": ["file_inspection"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "inspect_file",
                    "status": "success",
                    "result_evidence": {
                        "kind": "file_inspection",
                        "path": "README.md",
                        "sha256": "a" * 64,
                    },
                }],
            }],
        })
        self.assertEqual(result["status"], "evidence_verified")
        self.assertEqual(result["verified_checks"][0]["type"], "file_inspection")
        self.assertEqual(result["verified_checks"][0]["path"], "README.md")
        self.assertIn("快照", result["verified_checks"][0]["message"])
        self.assertTrue(result["ready_for_owner_review"])
        self.assertFalse(result["goal_completed"])


    def test_file_inspection_must_match_declared_evidence_target_path(self):
        step = {
            "required_evidence": ["file_inspection"],
            "evidence_target_paths": ["src/jarvis/config.py"],
            "execution_attempts": [{
                "status": "reported",
                "tool_events": [{
                    "tool_name": "inspect_file",
                    "status": "success",
                    "result_evidence": {
                        "kind": "file_inspection",
                        "path": "README.md",
                        "sha256": "a" * 64,
                    },
                }],
            }],
        }
        result = verify_execution_evidence(step)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["ready_for_owner_review"])
        self.assertFalse(any(
            item.get("type") == "file_inspection"
            for item in result["verified_checks"]
        ))

        step["execution_attempts"][0]["tool_events"][0]["result_evidence"]["path"] = "src/jarvis/config.py"
        matched = verify_execution_evidence(step)
        self.assertEqual(matched["status"], "evidence_verified")
        self.assertTrue(matched["ready_for_owner_review"])


if __name__ == "__main__":
    unittest.main()
