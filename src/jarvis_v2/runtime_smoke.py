"""Opt-in Windows desktop and Chromium runtime smoke checks.

This command creates a temporary browser profile, launches a real visible
Chromium instance, inspects its blank initial page, and closes it. It never
visits a website or touches the owner's normal browser profile.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any


def check_desktop_shell() -> dict[str, Any]:
    """Initialize and render the real JARVIS desktop shell in an isolated home."""
    if sys.platform != "win32":
        return {"name": "Desktop HUD", "status": "skipped", "detail": "此 smoke test 面向 Windows。"}
    root = None
    app = None
    previous_home = os.environ.get("JARVIS_HOME")
    try:
        import tkinter as tk

        from .desktop import JarvisDesktop, create_runtime

        with tempfile.TemporaryDirectory(prefix="jarvis-desktop-smoke-") as directory:
            os.environ["JARVIS_HOME"] = directory
            try:
                brain, memory, tools = create_runtime()
                root = tk.Tk()
                app = JarvisDesktop(root, brain, memory, tools)
                root.update_idletasks()
                root.update()
                if not root.winfo_exists():
                    raise RuntimeError("JARVIS 桌面窗口初始化后未保持有效")
                app.close()
                app = None
                root = None
                return {
                    "name": "Desktop HUD",
                    "status": "ok",
                    "detail": "真实 JARVIS Desktop、HUD、任务/能力面板和聊天输入区已初始化、完成事件刷新并正常关闭。",
                }
            finally:
                if previous_home is None:
                    os.environ.pop("JARVIS_HOME", None)
                else:
                    os.environ["JARVIS_HOME"] = previous_home
    except Exception as exc:
        return {
            "name": "Desktop HUD", "status": "error",
            "detail": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
    finally:
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
        elif root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def check_browser() -> dict[str, Any]:
    """Launch real Chromium against a temporary profile without network access."""
    if sys.platform != "win32":
        return {"name": "Chromium", "status": "skipped", "detail": "此 smoke test 面向 Windows。"}
    from .browser_controller import BrowserController

    controller = None
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-runtime-smoke-") as directory:
            profile = Path(directory) / "profile"
            controller = BrowserController(profile_dir=profile)
            raw = controller.inspect()
            try:
                result = json.loads(raw)
            except (TypeError, ValueError):
                result = {}
            if result.get("status") != "no_page":
                raise RuntimeError(
                    f"Chromium 启动后的空白页检查异常：{result.get('status', 'invalid_response')}"
                )
            if not profile.is_dir():
                raise RuntimeError("Chromium 未创建本次 smoke test 的临时 profile")
            close_result = controller.close()
            controller = None
            if "已关闭" not in close_result:
                raise RuntimeError(f"Chromium 未能确认关闭：{close_result[:200]}")
            return {
                "name": "Chromium",
                "status": "ok",
                "detail": "真实 Chromium 已启动；空白页只读检查成功；会话已关闭；未访问网络。",
            }
    except Exception as exc:
        return {
            "name": "Chromium", "status": "error",
            "detail": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
    finally:
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass


def run_smoke(
    *, include_browser: bool = False, include_desktop: bool = True,
) -> dict[str, Any]:
    checks = []
    if include_desktop:
        checks.append(check_desktop_shell())
    if include_browser:
        checks.append(check_browser())
    errors = [item for item in checks if item["status"] == "error"]
    return {
        "status": "error" if errors else "ok",
        "platform": platform.platform(),
        "checks": checks,
        "network_access": False,
        "owner_profile_used": False,
    }


def format_report(report: dict[str, Any]) -> str:
    labels = {"ok": "通过", "error": "失败", "skipped": "跳过"}
    lines = [
        f"JARVIS Windows Runtime Smoke Test：{labels.get(report.get('status'), '未知')}",
        f"系统：{report.get('platform', '未知')}",
    ]
    lines.extend(
        f"- [{labels.get(item.get('status'), '未知')}] {item.get('name')}: {item.get('detail')}"
        for item in report.get("checks", [])
    )
    lines.append("本测试使用临时浏览器配置，不使用主人浏览器配置；不访问网站。")
    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="Run real Windows GUI/runtime smoke checks.")
    parser.add_argument(
        "--browser", action="store_true",
        help="also launch the installed Playwright Chromium and inspect its blank page",
    )
    parser.add_argument(
        "--browser-only", action="store_true",
        help="run only the isolated Chromium check (useful in a separate process from Tk)",
    )
    args = parser.parse_args()
    report = run_smoke(
        include_browser=args.browser or args.browser_only,
        include_desktop=not args.browser_only,
    )
    print(format_report(report))
    return 1 if report["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
