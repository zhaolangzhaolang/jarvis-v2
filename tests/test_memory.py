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

    def test_recent_returns_only_the_newest_twenty_messages_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for index in range(25):
                memory.add("user", f"message-{index}")

            recent = memory.recent()

            self.assertEqual(len(recent), 20)
            self.assertEqual(recent[0]["content"], "message-5")
            self.assertEqual(recent[-1]["content"], "message-24")


    def test_recent_accepts_zero_and_rejects_invalid_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "one message")

            self.assertEqual(memory.recent(0), [])
            for invalid in (-1, 101, 1.5, "20", True):
                with self.subTest(limit=invalid):
                    with self.assertRaises(ValueError):
                        memory.recent(invalid)


if __name__ == "__main__":
    unittest.main()
