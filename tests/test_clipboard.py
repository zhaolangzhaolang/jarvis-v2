import sys
import types
import unittest
from unittest.mock import patch

from jarvis_v2 import clipboard


class _FakeRoot:
    def __init__(self, fail=False):
        self.fail = fail
        self.hidden = False
        self.cleared = False
        self.copied = None
        self.updated = False
        self.destroyed = False

    def withdraw(self):
        self.hidden = True

    def clipboard_clear(self):
        self.cleared = True

    def clipboard_append(self, value):
        if self.fail:
            raise _FakeTclError("clipboard unavailable")
        self.copied = value

    def update(self):
        self.updated = True

    def destroy(self):
        self.destroyed = True


class _FakeTclError(Exception):
    pass


class ClipboardTests(unittest.TestCase):
    def test_copies_text_and_does_not_echo_or_log_content(self):
        root = _FakeRoot()
        fake_tkinter = types.SimpleNamespace(Tk=lambda **kwargs: root, TclError=_FakeTclError)
        secret = "owner-provided text that should not be echoed"
        with patch.dict(sys.modules, {"tkinter": fake_tkinter}):
            result = clipboard.copy_to_clipboard(secret)

        self.assertTrue(root.hidden)
        self.assertTrue(root.cleared)
        self.assertEqual(root.copied, secret)
        self.assertTrue(root.updated)
        self.assertTrue(root.destroyed)
        self.assertIn("已将", result)
        self.assertNotIn(secret, result)

    def test_rejects_empty_and_oversized_text(self):
        with self.assertRaisesRegex(ValueError, "不能为空"):
            clipboard.copy_to_clipboard("")
        with self.assertRaisesRegex(ValueError, "不能超过"):
            clipboard.copy_to_clipboard("x" * (clipboard._MAX_CLIPBOARD_CHARS + 1))

    def test_missing_tk_support_is_reported_as_tool_failure(self):
        with patch.dict(sys.modules, {"tkinter": None}):
            with self.assertRaisesRegex(RuntimeError, "未安装 Tk 支持"):
                clipboard.copy_to_clipboard("copy me")

    def test_clipboard_error_is_reported_as_tool_failure_and_destroys_root(self):
        root = _FakeRoot(fail=True)
        fake_tkinter = types.SimpleNamespace(Tk=lambda **kwargs: root, TclError=_FakeTclError)
        with patch.dict(sys.modules, {"tkinter": fake_tkinter}):
            with self.assertRaisesRegex(RuntimeError, "剪贴板写入失败"):
                clipboard.copy_to_clipboard("copy me")
        self.assertTrue(root.destroyed)


if __name__ == "__main__":
    unittest.main()
