"""Tests for bounded workspace access and explicit backed-up edits."""
from __future__ import annotations
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from jarvis_v2.workspace import read_workspace_file, search_workspace, describe_workspace, write_workspace_file, inspect_workspace_file, preview_workspace_file_change, preview_workspace_file_creation

class WorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "sample.py").write_text("JARVIS workspace test\n", encoding="utf-8")
        self.env = patch.dict(os.environ, {"JARVIS_WORKSPACE": str(self.root)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_reads_relative_utf8_file(self) -> None:
        self.assertIn("JARVIS workspace test", read_workspace_file("src/sample.py"))

    def test_rejects_parent_traversal(self) -> None:
        with self.assertRaises(ValueError):
            read_workspace_file("../outside.txt")

    def test_search_finds_text(self) -> None:
        self.assertIn("src/sample.py:1", search_workspace("workspace"))

    def test_search_reports_incomplete_when_a_file_cannot_be_read(self) -> None:
        original = Path.read_text

        def read_text_with_one_failure(path, *args, **kwargs):
            if path.name == "sample.py":
                raise PermissionError("denied")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text_with_one_failure):
            result = search_workspace("workspace")

        self.assertIn("搜索部分完成", result)
        self.assertIn("结果可能不完整", result)
        self.assertIn("读取失败文件 1 个", result)

    def test_search_reports_incomplete_when_directory_traversal_fails(self) -> None:
        original_walk = os.walk

        def walk_with_error(top, *args, **kwargs):
            onerror = kwargs.get("onerror")
            if onerror is not None:
                onerror(PermissionError("denied"))
            yield from original_walk(top, *args, **kwargs)

        with patch("jarvis_v2.workspace.os.walk", walk_with_error):
            result = search_workspace("workspace")

        self.assertIn("搜索部分完成", result)
        self.assertIn("无法遍历目录 1 个", result)

    def test_search_does_not_follow_file_symlinks_outside_workspace(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside-secret.txt"
        outside.write_text("private-external-marker\\n", encoding="utf-8")
        link = self.root / "src" / "external-link.txt"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            outside.unlink(missing_ok=True)
            self.skipTest("file symlinks are not available in this environment")
        try:
            result = search_workspace("private-external-marker")
            self.assertNotIn("external-link.txt", result)
            self.assertIn("跳过符号链接文件 1 个", result)
            self.assertIn("没有找到匹配内容", result)
        finally:
            outside.unlink(missing_ok=True)

    def test_search_reports_result_limit_as_incomplete(self) -> None:
        target = self.root / "src" / "many.txt"
        target.write_text("workspace\n" * 90, encoding="utf-8")

        result = search_workspace("workspace")

        self.assertIn("已达到 80 条结果上限", result)
        self.assertIn("当前结果不完整", result)

    def test_inspect_returns_exact_sha256_and_content(self) -> None:
        content = (self.root / "src" / "sample.py").read_bytes()
        result = inspect_workspace_file("src/sample.py")
        self.assertIn(hashlib.sha256(content).hexdigest(), result)
        self.assertIn("JARVIS workspace test", result)

    def test_preview_returns_diff_without_modifying_file(self) -> None:
        target = self.root / "src" / "sample.py"
        original = target.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        preview = json.loads(preview_workspace_file_change(
            "src/sample.py", "updated = True\n", digest
        ))
        self.assertEqual(preview["status"], "preview_ready")
        self.assertTrue(preview["approval_required"])
        self.assertFalse(preview["write_performed"])
        self.assertIn("-JARVIS workspace test", preview["diff"])
        self.assertEqual(target.read_bytes(), original)

    def test_preview_rejects_stale_hash(self) -> None:
        with self.assertRaisesRegex(ValueError, "文件已变化"):
            preview_workspace_file_change("src/sample.py", "changed", "0" * 64)

    def test_preview_rejects_unsafe_path(self) -> None:
        with self.assertRaises(ValueError):
            preview_workspace_file_change("../outside.py", "changed", "0" * 64)

    def test_preview_new_file_is_read_only_and_requires_existing_parent(self) -> None:
        preview = json.loads(preview_workspace_file_creation("src/new_module.py", "VALUE = 7\n"))
        self.assertEqual(preview["operation"], "create")
        self.assertTrue(preview["approval_required"])
        self.assertFalse(preview["write_performed"])
        self.assertIn("+VALUE = 7", preview["diff"])
        self.assertFalse((self.root / "src" / "new_module.py").exists())
        with self.assertRaises(ValueError):
            preview_workspace_file_creation("missing/new.py", "pass\n")

    def test_create_new_file_is_exclusive_and_never_overwrites(self) -> None:
        from jarvis_v2.workspace import create_workspace_file
        result = create_workspace_file("src/new_module.py", "VALUE = 7\n")
        self.assertIn("新文件 SHA-256：", result)
        self.assertEqual((self.root / "src" / "new_module.py").read_text(encoding="utf-8"), "VALUE = 7\n")
        with self.assertRaises(ValueError):
            create_workspace_file("src/new_module.py", "VALUE = 8\n")

    def test_write_requires_matching_hash_and_creates_backup(self) -> None:
        target = self.root / "src" / "sample.py"
        original = target.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        with patch.dict(os.environ, {"JARVIS_HOME": str(self.root / ".jarvis-home")}):
            result = write_workspace_file("src/sample.py", "updated content\n", digest)
            self.assertIn("备份：", result)
            self.assertEqual(target.read_text(encoding="utf-8"), "updated content\n")
            backups = list((self.root / ".jarvis-home" / "backups").rglob("sample.py"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)

    def test_write_rejects_stale_hash(self) -> None:
        with self.assertRaises(ValueError):
            write_workspace_file("src/sample.py", "changed", "incorrect-hash")

    def test_write_does_not_create_new_files(self) -> None:
        with self.assertRaises(ValueError):
            write_workspace_file("src/new.py", "content", "some-hash")

    def test_workspace_overview_shows_project_entries(self) -> None:
        self.assertIn("src/", describe_workspace())

if __name__ == "__main__":
    unittest.main()
