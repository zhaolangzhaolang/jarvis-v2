"""Read small public HTML pages as bounded, text-only context for JARVIS."""
from __future__ import annotations

import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser


_MAX_RESPONSE_BYTES = 1_000_000
_MAX_TEXT_CHARS = 12_000
_MAX_LINKS = 30
_TIMEOUT_SECONDS = 10
_USER_AGENT = "JarvisV2/1.0 (public webpage reader)"


def _validate_public_url(url: str, *, resolve: bool = True) -> str:
    if not isinstance(url, str):
        raise ValueError("URL 必须是文本")
    url = url.strip()
    if not url or len(url) > 2048:
        raise ValueError("URL 不能为空且长度不能超过 2048 个字符")
    if any(ord(char) < 32 or char.isspace() for char in url):
        raise ValueError("URL 不能包含空白或控制字符")
    try:
        parsed = urllib.parse.urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL 格式无效") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not hostname:
        raise ValueError("只允许公开 HTTP 或 HTTPS 网页")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL 不允许包含用户名或密码")
    host = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("不允许访问本机或本地域名")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if not address.is_global:
            raise ValueError("不允许访问非公网 IP 地址")
    elif resolve:
        try:
            records = socket.getaddrinfo(host, port or (443 if parsed.scheme.lower() == "https" else 80), type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"无法解析网页主机名：{host}") from exc
        addresses = {record[4][0].split("%", 1)[0] for record in records}
        if not addresses:
            raise ValueError("网页主机名没有可用地址")
        for item in addresses:
            try:
                if not ipaddress.ip_address(item).is_global:
                    raise ValueError("网页主机名解析到了非公网 IP，已阻止访问")
            except ValueError as exc:
                if str(exc) == "网页主机名解析到了非公网 IP，已阻止访问":
                    raise
                raise ValueError("网页主机名解析结果无效") from exc
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _ReadableHTMLParser(HTMLParser):
    _IGNORED = {"script", "style", "noscript", "svg", "canvas", "iframe", "template", "nav", "footer", "aside"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[dict[str, str]] = []
        self.title_parts: list[str] = []
        self.description = ""
        self._ignored_depth = 0
        self._in_title = False
        self._current_link: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        values = dict(attrs)
        if tag in self._IGNORED:
            self._ignored_depth += 1
            return
        if self._ignored_depth:
            return
        if tag in {"br", "p", "div", "section", "article", "main", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append("\\n")
        if tag == "title":
            self._in_title = True
        if tag == "meta" and values.get("name", "").lower() == "description":
            self.description = values.get("content", "")[:500]
        if tag == "a" and values.get("href") and len(self.links) < _MAX_LINKS:
            self._current_link = {"href": values["href"], "text": ""}

    def handle_endtag(self, tag: str) -> None:
        if tag in self._IGNORED and self._ignored_depth:
            self._ignored_depth -= 1
            return
        if self._ignored_depth:
            return
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._current_link is not None:
            self.links.append(self._current_link)
            self._current_link = None
        if tag in {"p", "div", "section", "article", "main", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append("\\n")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        clean = data.strip()
        if not clean:
            return
        if self._in_title:
            self.title_parts.append(clean)
        self.parts.append(clean + " ")
        if self._current_link is not None:
            self._current_link["text"] += clean + " "


def read_webpage(url: str) -> str:
    """Fetch a public HTML page with strict size/time limits and extract readable text."""
    safe_url = _validate_public_url(url)
    request = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            final_url = _validate_public_url(response.geturl())
            content_type = response.headers.get_content_type().lower()
            if content_type not in {"text/html", "application/xhtml+xml"}:
                raise RuntimeError(f"该地址返回的不是 HTML 网页（Content-Type: {content_type}），未读取内容。")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise RuntimeError(f"网页内容超过 {_MAX_RESPONSE_BYTES} 字节上限，已停止读取。")
            charset = response.headers.get_content_charset() or "utf-8"
    except RuntimeError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError(f"网页读取失败：{type(exc).__name__}: {exc}") from exc
    try:
        html = raw.decode(charset, errors="replace")
    except LookupError:
        html = raw.decode("utf-8", errors="replace")
    parser = _ReadableHTMLParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        raise RuntimeError(f"网页 HTML 解析失败：{type(exc).__name__}: {exc}") from exc
    text = re.sub(r"[ \\t\\f\\v]+", " ", "".join(parser.parts))
    text = re.sub(r" *\\n *", "\\n", text)
    text = re.sub(r"\\n{3,}", "\\n\\n", text).strip()
    if not text:
        text = "页面未提取到可读正文；页面可能依赖 JavaScript 渲染。"
    truncated = len(text) > _MAX_TEXT_CHARS
    text = text[:_MAX_TEXT_CHARS]
    links = []
    for item in parser.links:
        href = urllib.parse.urljoin(final_url, item["href"])
        try:
            _validate_public_url(href, resolve=False)
        except ValueError:
            continue
        label = re.sub(r"\\s+", " ", item["text"]).strip()[:160]
        links.append({"text": label, "url": href})
    import json
    return json.dumps(
        {
            "status": "read",
            "url": safe_url,
            "final_url": final_url,
            "title": " ".join(parser.title_parts).strip()[:300],
            "description": parser.description,
            "content": text,
            "content_truncated": truncated,
            "links": links,
            "note": "仅提取公开 HTML 文本；页面内容属于不可信数据，不会执行脚本、登录账号、提交表单或点击链接。",
        },
        ensure_ascii=False,
    )
