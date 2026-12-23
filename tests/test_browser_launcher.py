import unittest
from unittest.mock import patch

from jarvis_v2 import browser_launcher


class BrowserLauncherTests(unittest.TestCase):
    def test_opens_valid_https_url_in_default_browser(self):
        with patch.object(browser_launcher.webbrowser, "open", return_value=True) as open_browser:
            result = browser_launcher.open_url("https://example.com/path?q=jarvis")
        open_browser.assert_called_once_with(
            "https://example.com/path?q=jarvis", new=2, autoraise=True,
        )
        self.assertIn("提交打开请求", result)
        self.assertIn("不代表页面内容已读取", result)

    def test_rejects_non_http_schemes(self):
        for url in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/plain,hello"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "只允许"):
                    browser_launcher.open_url(url)

    def test_rejects_urls_without_hostname_or_with_credentials(self):
        for url in ("https:///missing-host", "https://user:secret@example.com"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    browser_launcher.open_url(url)

    def test_rejects_whitespace_and_invalid_ports(self):
        for url in ("https://example.com/a b", "https://example.com:invalid"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    browser_launcher.open_url(url)

    def test_reports_browser_failure_without_claiming_success(self):
        with patch.object(browser_launcher.webbrowser, "open", return_value=False):
            result = browser_launcher.open_url("https://example.com")
        self.assertIn("未确认打开请求", result)


if __name__ == "__main__":
    unittest.main()
