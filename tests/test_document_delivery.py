"""Tests for independent owner-approved document delivery."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.document_delivery import (
    execute_approved_document_delivery,
    list_pending_document_deliveries,
    prepare_document_delivery,
    reject_pending_document_delivery,
)


class DocumentDeliveryTests(unittest.TestCase):
    def test_new_json_document_waits_for_owner_and_does_not_run_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            home = Path(temp) / "home"
            workspace.mkdir()
            home.mkdir()
            content = json.dumps({"title": "Research", "items": [1, 2]}, ensure_ascii=False)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace), "JARVIS_HOME": str(home)}):
                proposal = json.loads(prepare_document_delivery("report.json", content))
                self.assertEqual(proposal["status"], "awaiting_owner_approval")
                self.assertFalse(proposal["write_performed"])
                self.assertFalse(proposal["tests_scheduled"])
                self.assertIn("/approve-document ", proposal["approval_instruction"])
                self.assertFalse((workspace / "report.json").exists())

                result = json.loads(execute_approved_document_delivery(proposal["approval_id"]))
                self.assertEqual(result["status"], "delivered")
                self.assertTrue(result["write_performed"])
                self.assertEqual(result["verification_status"], "matched")
                self.assertEqual(result["verified_sha256"], result["proposed_sha256"])
                self.assertFalse(result["tests_scheduled"])
                self.assertEqual((workspace / "report.json").read_text(encoding="utf-8"), content)
                self.assertEqual(
                    result["proposed_sha256"],
                    hashlib.sha256(content.encode("utf-8")).hexdigest(),
                )
                with self.assertRaisesRegex(ValueError, "不存在、已使用或已过期"):
                    execute_approved_document_delivery(proposal["approval_id"])

    def test_existing_markdown_document_is_backed_up_and_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            home = Path(temp) / "home"
            workspace.mkdir()
            home.mkdir()
            target = workspace / "report.md"
            target.write_text("# Old report\n", encoding="utf-8")
            old_digest = hashlib.sha256(target.read_bytes()).hexdigest()
            new_content = "# Final report\n\n## Findings\nReady.\n"
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace), "JARVIS_HOME": str(home)}):
                proposal = json.loads(
                    prepare_document_delivery("report.md", new_content, old_digest)
                )
                self.assertEqual(proposal["operation"], "replace")
                self.assertIn("--- a/report.md", proposal["diff"])
                result = json.loads(execute_approved_document_delivery(proposal["approval_id"]))
                self.assertEqual(result["status"], "delivered")
                self.assertEqual(target.read_text(encoding="utf-8"), new_content)
                backups = list((home / "backups").rglob("report.md"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_text(encoding="utf-8"), "# Old report\n")

    def test_stale_document_proposal_is_consumed_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            target = workspace / "notes.txt"
            target.write_text("original\n", encoding="utf-8")
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                proposal = json.loads(prepare_document_delivery("notes.txt", "proposed\n", digest))
                target.write_text("changed outside JARVIS\n", encoding="utf-8")
                result = json.loads(execute_approved_document_delivery(proposal["approval_id"]))
                self.assertEqual(result["status"], "preflight_failed")
                self.assertFalse(result["write_performed"])
                self.assertEqual(target.read_text(encoding="utf-8"), "changed outside JARVIS\n")
                with self.assertRaisesRegex(ValueError, "不存在、已使用或已过期"):
                    execute_approved_document_delivery(proposal["approval_id"])

    def test_owner_can_review_and_reject_a_pending_document_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                proposal = json.loads(
                    prepare_document_delivery("review.md", "# Review\\n\\nApproved text.\\n")
                )
                pending = next(
                    item for item in list_pending_document_deliveries()
                    if item["approval_id"] == proposal["approval_id"]
                )
                self.assertIn("# Review", pending["diff"])
                self.assertEqual(pending["path"], "review.md")
                self.assertTrue(reject_pending_document_delivery(proposal["approval_id"]))
                self.assertFalse((workspace / "review.md").exists())
                with self.assertRaisesRegex(ValueError, "不存在、已使用或已过期"):
                    execute_approved_document_delivery(proposal["approval_id"])

    def test_rejects_invalid_formats_empty_content_and_oversized_documents(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                with self.assertRaisesRegex(ValueError, "仅支持"):
                    prepare_document_delivery("artifact.exe", "content")
                with self.assertRaisesRegex(ValueError, "JSON 文档格式无效"):
                    prepare_document_delivery("artifact.json", "{broken")
                with self.assertRaisesRegex(ValueError, "CSV 文档格式无效"):
                    prepare_document_delivery("artifact.csv", '"unclosed')
                with self.assertRaisesRegex(ValueError, "不能为空"):
                    prepare_document_delivery("artifact.md", "   ")
                with self.assertRaisesRegex(ValueError, "超过"):
                    prepare_document_delivery("large.txt", "x" * 256_001)


if __name__ == "__main__":
    unittest.main()
