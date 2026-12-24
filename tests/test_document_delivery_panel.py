"""Formatting tests for the Windows document approval panel."""
from __future__ import annotations

import unittest

from jarvis_v2.document_delivery_panel import (
    format_document_delivery_result,
    format_pending_document_delivery,
)


class DocumentDeliveryPanelFormattingTests(unittest.TestCase):
    def test_pending_review_shows_full_diff_and_exact_task_binding(self):
        item = {
            "approval_id": "approval-123",
            "path": "reports/final.md",
            "operation": "replace",
            "current_sha256": "a" * 64,
            "proposed_sha256": "b" * 64,
            "task_context": {
                "task_id": "task-123", "step_index": 2, "attempt_id": "attempt-456",
            },
            "diff": "--- a/reports/final.md\n+++ b/reports/final.md\n+Final content\n",
        }
        rendered = format_pending_document_delivery(item)
        self.assertIn("reports/final.md", rendered)
        self.assertIn("CURRENT SHA-256: " + "a" * 64, rendered)
        self.assertIn("PROPOSED SHA-256: " + "b" * 64, rendered)
        self.assertIn("TASK: task-123 / STEP 2", rendered)
        self.assertIn("+Final content", rendered)

    def test_result_does_not_overstate_semantic_or_factual_validation(self):
        rendered = format_document_delivery_result({
            "status": "delivered",
            "path": "reports/final.md",
            "write_performed": True,
            "verified_sha256": "b" * 64,
            "task_context": {"task_id": "task-123", "step_index": 2},
            "task_evidence_recorded": True,
        })
        self.assertIn("POST-WRITE HASH: " + "b" * 64, rendered)
        self.assertIn("TASK EVIDENCE RECORDED: True", rendered)
        self.assertIn("SEMANTIC / FACTUAL VALIDATION: not performed", rendered)
        self.assertIn("CODE TESTS: not scheduled", rendered)


if __name__ == "__main__":
    unittest.main()
