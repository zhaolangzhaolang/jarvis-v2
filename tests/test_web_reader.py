import io
import json
import unittest
from email.message import Message
from unittest.mock import patch

from jarvis_v2 import web_reader


class _FakeResponse(io.BytesIO):
    def __init__(self, body, content_type="text/html; charset=utf-8", url="https://example.com/page"):
        super().__init__(body)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _FakeOpener:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        return self.response


class WebReaderTests(unittest.TestCase):
    def test_reads_public_html_and_extracts_text_title_and_links(self):
        html = b"""<html><head><title>Example Article</title>
        <meta name="description" content="A short description"></head>
        <body><nav>Navigation should be ignored</nav><main><h1>Welcome</h1>
        <p>Readable page text.</p><script>secret_token = 'no'</script>
        <a href="/details">Details page</a></main></body></html>"""
        response = _FakeResponse(html)
        opener = _FakeOpener(response)
        with (
            patch.object(web_reader.urllib.request, "build_opener", return_value=opener),
            patch.object(web_reader.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("93.184.216.34", 443)),
            ]),
        ):
            result = json.loads(web_reader.read_webpage("https://example.com/page"))

        self.assertEqual(result["status"], "read")
        self.assertEqual(result["title"], "Example Article")
        self.assertEqual(result["description"], "A short description")
        self.assertIn("Welcome", result["content"])
        self.assertIn("Readable page text.", result["content"])
        self.assertIn("\\n", result["content"])
        self.assertNotIn("secret_token", result["content"])
        self.assertNotIn("Navigation should be ignored", result["content"])
        self.assertEqual(result["links"][0]["url"], "https://example.com/details")
        self.assertEqual(opener.calls[0][1], web_reader._TIMEOUT_SECONDS)
        self.assertIn("不可信数据", result["note"])

    def test_blocks_local_private_and_non_http_urls_before_network_access(self):
        for url in (
            "http://localhost/admin",
            "http://127.0.0.1/",
            "http://192.168.1.1/",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                with patch.object(web_reader.urllib.request, "build_opener") as build:
                    with self.assertRaises(ValueError):
                        web_reader.read_webpage(url)
                    build.assert_not_called()

    def test_blocks_public_hostnames_that_resolve_to_private_addresses(self):
        with (
            patch.object(web_reader.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("10.0.0.8", 443)),
            ]),
            patch.object(web_reader.urllib.request, "build_opener") as build,
        ):
            with self.assertRaisesRegex(ValueError, "非公网 IP"):
                web_reader.read_webpage("https://example.com")
        build.assert_not_called()

    def test_rejects_non_html_content_type_as_tool_failure(self):
        response = _FakeResponse(b"not html", content_type="application/pdf")
        opener = _FakeOpener(response)
        with (
            patch.object(web_reader.urllib.request, "build_opener", return_value=opener),
            patch.object(web_reader.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("93.184.216.34", 443)),
            ]),
        ):
            with self.assertRaisesRegex(RuntimeError, "不是 HTML 网页"):
                web_reader.read_webpage("https://example.com/file.pdf")

    def test_stops_when_response_exceeds_one_megabyte_as_tool_failure(self):
        response = _FakeResponse(b"x" * (web_reader._MAX_RESPONSE_BYTES + 1))
        opener = _FakeOpener(response)
        with (
            patch.object(web_reader.urllib.request, "build_opener", return_value=opener),
            patch.object(web_reader.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("93.184.216.34", 443)),
            ]),
        ):
            with self.assertRaisesRegex(RuntimeError, "字节上限"):
                web_reader.read_webpage("https://example.com/large")

    def test_network_errors_are_reported_as_tool_failures(self):
        opener = _FakeOpener(None)
        opener.open = lambda request, timeout: (_ for _ in ()).throw(OSError("connection reset"))
        with (
            patch.object(web_reader.urllib.request, "build_opener", return_value=opener),
            patch.object(web_reader.socket, "getaddrinfo", return_value=[
                (2, 1, 6, "", ("93.184.216.34", 443)),
            ]),
        ):
            with self.assertRaisesRegex(RuntimeError, "网页读取失败"):
                web_reader.read_webpage("https://example.com")

    def test_rejects_redirects_to_private_hosts(self):
        handler = web_reader._SafeRedirectHandler()
        with self.assertRaises(ValueError):
            handler.redirect_request(
                None, None, 302, "Found", {}, "http://127.0.0.1/private",
            )


if __name__ == "__main__":
    unittest.main()
