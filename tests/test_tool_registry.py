"""Tests for model-facing tool registry argument routing."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from jarvis_v2.tools import ToolRegistry


class ToolRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tools = ToolRegistry()

    def test_write_file_registry_call_routes_all_required_arguments(self) -> None:
        arguments = {
            "path": "src/sample.py",
            "content": "updated = True\n",
            "expected_sha256": "a" * 64,
        }
        with patch("jarvis_v2.tools.write_workspace_file", return_value="written") as write:
            result = self.tools.call("write_file", arguments)
        self.assertEqual(result, "written")
        write.assert_called_once_with(
            "src/sample.py", "updated = True\n", "a" * 64
        )

    def test_write_file_rejects_legacy_string_argument(self) -> None:
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("write_file", "src/sample.py")

    def test_write_file_requires_hash_in_registry_call(self) -> None:
        with self.assertRaisesRegex(ValueError, "expected_sha256"):
            self.tools.call(
                "write_file",
                {"path": "src/sample.py", "content": "updated"},
            )

    def test_model_schema_requires_hash_for_write_file(self) -> None:
        spec = next(
            item["function"]
            for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "write_file"
        )
        self.assertEqual(
            set(spec["parameters"]["required"]),
            {"path", "content", "expected_sha256"},
        )
        self.assertFalse(spec["parameters"]["additionalProperties"])


if __name__ == "__main__":
    unittest.main()
