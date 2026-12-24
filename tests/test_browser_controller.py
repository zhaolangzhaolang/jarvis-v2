import base64
import json
import unittest
from unittest.mock import patch

from jarvis_v2 import browser_controller
from jarvis_v2.browser_controller import compute_control_snapshot_id


class FakeResponse:
    status = 200


class FakeLocator:
    def __init__(self, *, text="", links=None, link=None, controls=None, control=None):
        self.text = text
        self.links = links or []
        self.link = link
        self.controls = controls or []
        self.control = control

    def inner_text(self, timeout=None):
        return self.text

    def evaluate_all(self, _script):
        return self.controls if self.controls else self.links

    def count(self):
        return 1 if self.link is not None else len(self.links)

    def is_visible(self):
        return bool(self.link and self.link.get("visible", True))

    def get_attribute(self, name):
        return self.link.get(name) if self.link else None

    def nth(self, index):
        return FakeLocator(control=self.controls[index])

    def evaluate(self, _script):
        return {**self.control, "visible": True}

    def fill(self, value, timeout=None):
        self.control["value"] = value

    def click(self, timeout=None):
        self.link["clicked"] = True


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self._title = "JARVIS test page"
        self.body = "Readable content"
        self.links = []
        self.controls = []
        self.link_locators = {}

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        return FakeResponse()

    def title(self):
        return self._title

    def screenshot(self, **kwargs):
        self.screenshot_options = kwargs
        return b"fake-png-bytes"

    def locator(self, selector):
        if selector == "body":
            return FakeLocator(text=self.body)
        if selector == "a[href]":
            return FakeLocator(links=self.links)
        if selector in {"input, textarea, select, button, [role='button']", "input:visible, textarea:visible, select:visible, button:visible, [role='button']:visible"}:
            return FakeLocator(controls=self.controls)
        raise AssertionError(selector)

    def get_by_role(self, role, name, exact):
        assert role == "link" and exact is True
        return self.link_locators[name]

    def wait_for_load_state(self, state, timeout=None):
        return None


class FakeContext:
    def __init__(self, page):
        self.pages = [page]

    def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page


class FakeRoute:
    def __init__(self, url):
        self.request = type("Request", (), {"url": url})()
        self.continued = False
        self.aborted = False

    def continue_(self):
        self.continued = True

    def abort(self):
        self.aborted = True


class BrowserControllerTests(unittest.TestCase):
    def setUp(self):
        self.controller = browser_controller.BrowserController()

    def test_navigate_uses_visible_page_and_reports_http_status(self):
        page = FakePage()
        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=lambda u, **k: u):
            result = json.loads(self.controller._dispatch(
                FakeContext(page), "navigate", "https://example.com",
            ))
        self.assertEqual(result["status"], "navigated")
        self.assertEqual(result["url"], "https://example.com")
        self.assertEqual(result["http_status"], 200)

    def test_inspect_controls_returns_only_visible_control_metadata(self):
        page = FakePage()
        page.url = "https://example.com"
        page.controls = [{
            "index": 1, "tag": "input", "role": "", "type": "email",
            "label": "Email", "placeholder": "name@example.com",
            "name": "email", "disabled": False, "required": True,
        }]
        result = json.loads(
            self.controller._dispatch(FakeContext(page), "inspect_controls", None)
        )
        self.assertEqual(result["status"], "controls_inspected")
        self.assertEqual(len(result["controls"]), 1)
        self.assertEqual(result["controls"][0]["label"], "Email")
        self.assertTrue(result["controls"][0]["required"])
        self.assertNotIn("value", result["controls"][0])

    def test_owner_approved_fill_checks_page_and_control_identity(self):
        page = FakePage()
        page.url = "https://example.com"
        page.controls = [{
            "tag": "input", "id": "email-field", "type": "email", "label": "Email",
            "name": "email", "placeholder": "name@example.com",
            "disabled": False,
        }]
        expected = {key: page.controls[0][key] for key in
                    ("tag", "id", "type", "label", "name", "placeholder")}
        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=lambda u, **k: u):
            result = json.loads(self.controller._dispatch(FakeContext(page), "fill_text", {
                "page_url": page.url, "control_index": 1,
                "expected_control": expected, "value": "owner@example.com",
                "snapshot_id": compute_control_snapshot_id(page.url, page.controls),
            }))
        self.assertEqual(result["status"], "text_filled")
        self.assertEqual(page.controls[0]["value"], "owner@example.com")
        self.assertNotIn("value", result)
        self.assertNotIn("owner@example.com", json.dumps(result))

    def test_owner_approved_fill_rejects_changed_page_or_control(self):
        page = FakePage()
        page.url = "https://example.com"
        page.controls = [{
            "tag": "input", "id": "password-field", "type": "password", "label": "Password",
            "name": "password", "placeholder": "", "disabled": False,
        }]
        expected = {key: page.controls[0][key] for key in
                    ("tag", "id", "type", "label", "name", "placeholder")}
        with self.assertRaisesRegex(ValueError, "普通文本控件"):
            self.controller._dispatch(FakeContext(page), "fill_text", {
                "page_url": page.url, "control_index": 1,
                "expected_control": expected, "value": "secret",
                "snapshot_id": compute_control_snapshot_id(page.url, page.controls),
            })
        with self.assertRaisesRegex(ValueError, "网页已变化"):
            self.controller._dispatch(FakeContext(page), "fill_text", {
                "page_url": "https://other.example", "control_index": 1,
                "expected_control": expected, "value": "secret",
            })

    def test_owner_approved_fill_rejects_stale_control_snapshot(self):
        page = FakePage()
        page.url = "https://example.com"
        page.controls = [{
            "tag": "input", "id": "email-field", "type": "email", "label": "Email",
            "name": "email", "placeholder": "name@example.com", "disabled": False,
        }]
        expected = {key: page.controls[0][key] for key in
                    ("tag", "id", "type", "label", "name", "placeholder")}
        approved_snapshot = compute_control_snapshot_id(page.url, page.controls)
        page.controls[0]["label"] = "Changed label"
        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=lambda u, **k: u):
            with self.assertRaisesRegex(ValueError, "快照已过期"):
                self.controller._dispatch(FakeContext(page), "fill_text", {
                    "page_url": page.url, "control_index": 1, "expected_control": expected,
                    "value": "owner@example.com", "snapshot_id": approved_snapshot,
                })
        self.assertNotIn("value", page.controls[0])

    def test_inspect_controls_without_page_returns_no_page(self):
        result = json.loads(
            self.controller._dispatch(FakeContext(FakePage()), "inspect_controls", None)
        )
        self.assertEqual(result["status"], "no_page")

    def test_screenshot_returns_bounded_png_payload_for_current_viewport(self):
        page = FakePage()
        page.url = "https://example.com"
        raw = self.controller._dispatch(FakeContext(page), "screenshot", None)
        result = json.loads(raw)
        self.assertEqual(result["status"], "screenshot")
        self.assertEqual(result["url"], "https://example.com")
        self.assertEqual(base64.b64decode(result["image_base64"]), b"fake-png-bytes")
        self.assertEqual(result["image_bytes"], len(b"fake-png-bytes"))
        self.assertFalse(page.screenshot_options["full_page"])
        self.assertEqual(page.screenshot_options["type"], "png")

    def test_screenshot_without_page_returns_no_page(self):
        result = json.loads(
            self.controller._dispatch(FakeContext(FakePage()), "screenshot", None)
        )
        self.assertEqual(result["status"], "no_page")

    def test_inspect_returns_bounded_untrusted_page_text_and_safe_links(self):
        page = FakePage()
        page.url = "https://example.com"
        page.body = "A" * (browser_controller._MAX_PAGE_TEXT + 5)
        page.links = [
            {"text": "About", "href": "https://example.com/about", "target": "", "download": False},
            {"text": "Local admin", "href": "http://127.0.0.1/admin", "target": "", "download": False},
            {"text": "New tab", "href": "https://example.com/new", "target": "_blank", "download": False},
        ]

        def validate(url, **kwargs):
            if "127.0.0.1" in url:
                raise ValueError("private address")
            return url

        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=validate):
            result = json.loads(self.controller._dispatch(FakeContext(page), "inspect", None))

        self.assertEqual(result["status"], "inspected")
        self.assertEqual(len(result["content"]), browser_controller._MAX_PAGE_TEXT)
        self.assertTrue(result["content_truncated"])
        self.assertEqual([item["text"] for item in result["links"]], ["About"])
        self.assertIn("不可信数据", result["note"])

    def test_click_link_requires_unique_visible_same_window_non_download_link(self):
        page = FakePage()
        page.url = "https://example.com"
        link = {"href": "https://example.com/next", "target": "", "download": None, "visible": True}
        locator = FakeLocator(link=link)
        page.link_locators["Continue"] = locator

        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=lambda u, **k: u):
            result = json.loads(self.controller._dispatch(FakeContext(page), "click_link", "Continue"))

        self.assertTrue(link["clicked"])
        self.assertEqual(result["status"], "link_clicked")

    def test_click_link_rejects_ambiguous_hidden_and_new_window_links(self):
        page = FakePage()
        page.url = "https://example.com"
        page.link_locators["Duplicate"] = FakeLocator(links=[{}, {}])
        page.link_locators["Hidden"] = FakeLocator(link={"href": "/hidden", "visible": False})
        page.link_locators["New tab"] = FakeLocator(link={"href": "/new", "target": "_blank"})

        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=lambda u, **k: u):
            for name, expected in (
                ("Duplicate", "匹配到 2 个"),
                ("Hidden", "不可见"),
                ("New tab", "新窗口"),
            ):
                with self.subTest(name=name):
                    with self.assertRaisesRegex(ValueError, expected):
                        self.controller._dispatch(FakeContext(page), "click_link", name)

    def test_request_guard_aborts_non_http_resources(self):
        route = FakeRoute("file:///C:/Windows/win.ini")
        self.controller._guard_request(route)
        self.assertTrue(route.aborted)
        self.assertFalse(route.continued)

    def test_local_fixture_navigation_requires_loopback_http_and_is_not_a_tool(self):
        rejected_host = json.loads(self.controller.navigate_local_fixture("http://localhost:8080/test"))
        rejected_scheme = json.loads(self.controller.navigate_local_fixture("https://127.0.0.1:8080/test"))
        self.assertEqual(rejected_host["status"], "error")
        self.assertEqual(rejected_scheme["status"], "error")
        self.assertIn("127.0.0.1", rejected_host["error"])
        with patch.object(self.controller, "_submit", return_value='{"status":"navigated"}') as submit:
            result = self.controller.navigate_local_fixture("http://127.0.0.1:8080/test")
        self.assertEqual(json.loads(result)["status"], "navigated")
        self.assertEqual(self.controller._local_fixture_origin, "http://127.0.0.1:8080")
        submit.assert_called_once_with("navigate", "http://127.0.0.1:8080/test")

    def test_local_fixture_request_guard_allows_only_the_exact_loopback_origin(self):
        self.controller._local_fixture_origin = "http://127.0.0.1:8080"
        allowed = FakeRoute("http://127.0.0.1:8080/fixture")
        blocked = FakeRoute("http://127.0.0.1:8081/other")
        self.controller._guard_request(allowed)
        self.controller._guard_request(blocked)
        self.assertTrue(allowed.continued)
        self.assertTrue(blocked.aborted)

    def test_invalid_navigation_url_is_rejected_before_starting_browser(self):
        with patch("jarvis_v2.browser_controller._validate_browser_url", side_effect=ValueError("blocked")):
            result = json.loads(self.controller.navigate("http://127.0.0.1"))
        self.assertEqual(result["status"], "error")
        self.assertIn("blocked", result["error"])
        self.assertIsNone(self.controller._thread)


if __name__ == "__main__":
    unittest.main()
