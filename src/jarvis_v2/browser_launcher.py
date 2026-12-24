"""Open explicitly requested HTTP(S) pages in the user's default browser."""
from __future__ import annotations

import webbrowser
from urllib.parse import urlsplit


def open_url(url: str) -> str:
    """Request that the default browser open a validated HTTP(S) URL."""
    if not isinstance(url, str):
        raise ValueError("URL 必须是文本")
    url = url.strip()
    if not url or len(url) > 2048:
        raise ValueError("URL 不能为空且长度不能超过 2048 个字符")
    if any(ord(char) < 32 or char.isspace() for char in url):
        raise ValueError("URL 不能包含空白或控制字符")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("URL 格式无效") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not hostname:
        raise ValueError("只允许打开包含有效主机名的 HTTP 或 HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL 不允许包含用户名或密码")
    try:
        opened = webbrowser.open(url, new=2, autoraise=True)
    except webbrowser.Error as exc:
        raise RuntimeError(f"默认浏览器无法打开该页面：{type(exc).__name__}: {exc}") from exc
    if not opened:
        raise RuntimeError("已尝试调用默认浏览器，但浏览器未确认打开请求。")
    return f"已向默认浏览器提交打开请求：{url}。这不代表页面内容已读取或任何表单已提交。"
