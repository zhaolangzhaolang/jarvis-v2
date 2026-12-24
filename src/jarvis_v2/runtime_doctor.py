"""Read-only local diagnostics for JARVIS runtime prerequisites."""
from __future__ import annotations

import importlib.util
import os
import platform
import sys
from pathlib import Path
from typing import Any


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def _browser_cache_root() -> Path:
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured and configured != "0":
        return Path(configured).expanduser()
    if configured == "0":
        spec = importlib.util.find_spec("playwright")
        if spec and spec.origin:
            return Path(spec.origin).resolve().parent / "driver" / "package" / ".local-browsers"
        return Path(sys.prefix) / ".local-browsers"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/ms-playwright"
    return Path.home() / ".cache/ms-playwright"


def _chromium_installed(cache_root: Path) -> bool:
    if not cache_root.is_dir():
        return False
    executable_parts = (
        ("chrome-win", "chrome.exe"),
        ("chrome-win64", "chrome.exe"),
        ("chrome-linux", "chrome"),
        ("chrome-linux64", "chrome"),
        ("chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"),
    )
    try:
        for version_dir in cache_root.glob("chromium-*"):
            if any((version_dir / Path(*parts)).is_file() for parts in executable_parts):
                return True
    except OSError:
        return False
    return False


def _data_directory_check() -> tuple[str, str]:
    data_dir = Path(os.environ.get("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()
    try:
        if data_dir.exists():
            if not data_dir.is_dir():
                return "error", f"数据目录不是文件夹：{data_dir}"
            writable = os.access(data_dir, os.W_OK)
        else:
            writable = data_dir.parent.exists() and os.access(data_dir.parent, os.W_OK)
        if not writable:
            return "error", f"数据目录不可写或父目录不可写：{data_dir}"
        state = "ok" if data_dir.exists() else "warning"
        suffix = "已存在且可写" if data_dir.exists() else "尚未创建；父目录可写，启动时将按需创建"
        return state, f"{data_dir}（{suffix}）"
    except OSError as exc:
        return "error", f"检查数据目录失败：{type(exc).__name__}"


def runtime_diagnostics() -> dict[str, Any]:
    """Return local prerequisite checks without creating files or launching apps."""
    checks: list[dict[str, str]] = []

    version_ok = sys.version_info >= (3, 11)
    checks.append({
        "name": "Python",
        "status": "ok" if version_ok else "error",
        "detail": f"{platform.python_version()}（要求 3.11+）",
    })

    tkinter_ok = _module_available("tkinter") and _module_available("_tkinter")
    checks.append({
        "name": "Tkinter",
        "status": "ok" if tkinter_ok else ("error" if sys.platform == "win32" else "warning"),
        "detail": "桌面 GUI 组件可导入" if tkinter_ok else "未检测到 Tkinter；桌面 HUD 无法启动",
    })

    playwright_ok = _module_available("playwright") and _module_available("playwright.sync_api")
    checks.append({
        "name": "Playwright",
        "status": "ok" if playwright_ok else "warning",
        "detail": "浏览器 Python 依赖已安装" if playwright_ok else "未安装（可选）；运行 pip install -e \".[browser]\"",
    })

    cache_root = _browser_cache_root()
    chromium_ok = playwright_ok and _chromium_installed(cache_root)
    checks.append({
        "name": "Chromium",
        "status": "ok" if chromium_ok else "warning",
        "detail": f"已安装（{cache_root}）" if chromium_ok else f"未检测到 Playwright Chromium（缓存目录：{cache_root}）；可运行 python -m playwright install chromium",
    })

    data_status, data_detail = _data_directory_check()
    checks.append({"name": "JARVIS 数据目录", "status": data_status, "detail": data_detail})

    required_errors = [item for item in checks if item["status"] == "error"]
    warnings = [item for item in checks if item["status"] == "warning"]
    return {
        "status": "error" if required_errors else ("warning" if warnings else "ok"),
        "platform": platform.platform(),
        "checks": checks,
        "read_only": True,
    }


def format_runtime_diagnostics(report: dict[str, Any]) -> str:
    """Format a concise owner-facing report."""
    labels = {"ok": "通过", "warning": "待处理", "error": "失败"}
    lines = [
        f"JARVIS Runtime Doctor：{labels.get(report.get('status'), '未知')}",
        f"系统：{report.get('platform', '未知')}",
    ]
    for item in report.get("checks", []):
        status = labels.get(item.get("status"), "未知")
        lines.append(f"- [{status}] {item.get('name', '检查项')}：{item.get('detail', '')}")
    lines.append("本次检查为只读：不会安装依赖、创建目录、启动浏览器或修改系统设置。")
    return "\n".join(lines)


def main() -> int:
    report = runtime_diagnostics()
    print(format_runtime_diagnostics(report))
    return 1 if report["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
