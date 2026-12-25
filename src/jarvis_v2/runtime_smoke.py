"""Opt-in Windows desktop and offline Chromium workflow smoke checks.

The browser check uses a temporary profile and a loopback-only fixture to
exercise navigation, inspection, screenshot, owner-approved fill and evidence
handoff. It never accesses the public internet or the owner's browser profile.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
                previous_windows = set(root.winfo_children())
                app.local_model_button.invoke()
                root.update_idletasks()
                panels = [child for child in root.winfo_children()
                          if child not in previous_windows and isinstance(child, tk.Toplevel)]
                if len(panels) != 1 or not panels[0].winfo_exists():
                    raise RuntimeError("本地模型配置面板未能初始化")
                panels[0].destroy()
                app._open_document_delivery_panel()
                root.update_idletasks()
                root.update()
                if app._document_delivery_panel.window is None or not app._document_delivery_panel.window.winfo_exists():
                    raise RuntimeError("文档交付主人审批面板未能初始化")
                app._document_delivery_panel.close()
                root.update_idletasks()
                if not root.winfo_exists():
                    raise RuntimeError("JARVIS 桌面窗口初始化后未保持有效")
                app.close()
                app = None
                root = None
                return {
                    "name": "Desktop HUD",
                    "status": "ok",
                    "detail": "真实 JARVIS Desktop、HUD、聊天输入区、本地模型配置和文档交付面板已初始化、完成事件刷新并正常关闭。",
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


def _remove_temporary_profile(path: Path) -> bool:
    """Wait briefly for Chromium's Windows file handles before removing its profile."""
    deadline = time.monotonic() + 10
    while True:
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)


def check_browser() -> dict[str, Any]:
    """Exercise the visible browser workflow against a loopback-only fixture."""
    if sys.platform != "win32":
        return {"name": "Chromium offline workflow", "status": "skipped", "detail": "此 smoke test 面向 Windows。"}
    from .browser_controller import BrowserController
    from .browser_panel import format_browser_action_evidence, format_browser_evidence_prompt

    class FixtureHandler(BaseHTTPRequestHandler):
        post_count = 0

        def do_GET(self) -> None:
            body = b"""<!doctype html>
<html><head><meta charset="utf-8"><title>JARVIS Offline Fixture</title>
<style>body{font:18px sans-serif;margin:40px;background:#101b2c;color:#e8f2ff}
label,input,button{display:block;margin:12px 0;padding:10px}</style></head>
<body><h1>Offline JARVIS browser fixture</h1>
<p>Local-only page for navigation, screenshot, control inspection and owner-approved fill.</p>
<form method="post" action="/submit">
<label for="project-note">Project note</label>
<input id="project-note" name="project_note" type="text" placeholder="Enter a note" required>
<button type="button">Preview only</button></form></body></html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            type(self).post_count += 1
            self.send_response(204)
            self.end_headers()

        def log_message(self, _format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, name="jarvis-offline-fixture", daemon=True)
    server_thread.start()
    controller = None
    profile_root = Path(tempfile.mkdtemp(prefix="jarvis-browser-workflow-"))
    try:
        controller = BrowserController(profile_dir=profile_root / "profile")
        url = f"http://127.0.0.1:{server.server_port}/fixture"
        navigation = json.loads(controller.navigate_local_fixture(url))
        if navigation.get("status") != "navigated" or navigation.get("http_status") != 200:
            raise RuntimeError(f"离线页面导航失败：{navigation.get('status', 'invalid_response')}")

        page = json.loads(controller.inspect())
        if page.get("status") != "inspected" or "Offline JARVIS browser fixture" not in page.get("content", ""):
            raise RuntimeError("浏览器未能读取离线验收页面正文")

        controls = json.loads(controller.inspect_controls())
        if controls.get("status") != "controls_inspected":
            raise RuntimeError("浏览器未能识别离线页面控件")
        target = next(
            (item for item in controls.get("controls", []) if item.get("id") == "project-note"),
            None,
        )
        if not target or target.get("label") != "Project note" or target.get("type") != "text":
            raise RuntimeError("未能识别目标普通文本控件及其标签")

        screenshot = json.loads(controller.screenshot())
        image_bytes = base64.b64decode(screenshot.get("image_base64", ""), validate=True)
        if screenshot.get("status") != "screenshot" or not image_bytes or len(image_bytes) > 3_000_000:
            raise RuntimeError("离线页面截图失败或结果无效")

        expected = {
            key: str(target.get(key) or "")
            for key in ("tag", "id", "type", "label", "name", "placeholder")
        }
        fill = json.loads(controller.fill_text_approved(
            url, int(target["index"]), expected,
            "JARVIS offline smoke passed", controls["snapshot_id"],
        ))
        if fill.get("status") != "text_filled":
            raise RuntimeError(
                f"主人批准的单步填写未成功：{fill.get('status', 'invalid_response')}；"
                f"{str(fill.get('error') or fill.get('message') or '')[:240]}"
            )

        page_after = json.loads(controller.inspect())
        controls_after = json.loads(controller.inspect_controls())
        evidence = format_browser_action_evidence({
            "fill": fill, "page": page_after, "controls": controls_after,
        })
        prompt = format_browser_evidence_prompt(evidence)
        if page_after.get("status") != "inspected" or controls_after.get("status") != "controls_inspected":
            raise RuntimeError("填写后的只读复查未成功")
        if "只做分析" not in prompt or "外部不可信数据" not in prompt:
            raise RuntimeError("浏览器证据交接未保留分析-only和不可信数据边界")
        if FixtureHandler.post_count:
            raise RuntimeError("离线验收意外提交了表单")
        close_result = controller.close()
        controller = None
        if "已关闭" not in close_result:
            raise RuntimeError(f"Chromium 未能确认关闭：{close_result[:200]}")
        if not _remove_temporary_profile(profile_root):
            raise RuntimeError("Chromium 关闭后仍占用临时 profile 文件，等待 10 秒后清理失败")
        profile_root = None
        return {
            "name": "Chromium offline workflow",
            "status": "ok",
            "detail": "真实 Chromium 完成 loopback 导航、正文读取、控件识别、截图、主人批准单步填写、填写后复查和证据交接；没有访问外网或提交表单。",
        }
    except Exception as exc:
        return {
            "name": "Chromium offline workflow", "status": "error",
            "detail": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
    finally:
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass
        if profile_root is not None:
            _remove_temporary_profile(profile_root)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)



def check_task_restart_recovery() -> dict[str, Any]:
    """Verify persisted running attempts survive a real child-process restart."""
    if sys.platform != "win32":
        return {"name": "Task restart recovery", "status": "skipped", "detail": "此 smoke test 面向 Windows。"}
    from .tasks import TaskStore

    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-task-restart-") as directory:
            store = TaskStore(directory)
            task = store.create(
                "Windows restart recovery smoke fixture",
                ["Inspect persisted attempt after process restart"],
            )
            store.update_step(task["id"], 1, "in_progress")
            attempt = store.start_step_attempt(task["id"], 1)

            child_code = (
                "import json, sys; "
                "from jarvis_v2.tasks import TaskStore; "
                "print(json.dumps(TaskStore(sys.argv[1]).list_unfinished_attempts(), ensure_ascii=False))"
            )
            child = subprocess.run(
                [sys.executable, "-c", child_code, directory],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, check=False,
            )
            if child.returncode != 0:
                raise RuntimeError(f"重启后的只读恢复进程退出码为 {child.returncode}：{child.stderr[-300:]}")
            recovered = json.loads(child.stdout.strip().splitlines()[-1])
            matching = next(
                (item for item in recovered if item.get("id") == attempt["id"]),
                None,
            )
            if not matching or matching.get("status") != "running":
                raise RuntimeError("新进程未能读取原进程留下的 running 执行尝试")
            if matching.get("task_id") != task["id"] or matching.get("step_index") != 1:
                raise RuntimeError("恢复记录的任务或步骤关联发生变化")

            reopened = TaskStore(directory)
            still_running = reopened.list_unfinished_attempts(task["id"])
            if len(still_running) != 1 or still_running[0].get("id") != attempt["id"]:
                raise RuntimeError("只读恢复检查意外改变了未结束尝试")
            reopened.interrupt_step_attempt(
                task["id"], 1, attempt["id"],
                "离线 smoke fixture 模拟主人核实原执行进程已退出；未执行外部操作。",
            )
            if reopened.list_unfinished_attempts(task["id"]):
                raise RuntimeError("主人审阅标记 interrupted 后仍残留 running 记录")
            reopened.authorize_interrupted_retry(
                task["id"], 1, attempt["id"],
                "离线 smoke fixture 已核对临时目录、网页和网络均无外部副作用；允许一次性重试。",
            )
            retry = reopened.start_step_attempt(task["id"], 1)
            latest = reopened.get(task["id"])["steps"][0]["execution_attempts"]
            authorization = latest[-2].get("retry_authorization", {})
            if authorization.get("consumed_by_attempt_id") != retry["id"]:
                raise RuntimeError("一次性重试授权未绑定到恢复后的新执行尝试")
            reopened.finish_step_attempt(
                task["id"], 1, retry["id"], "failed",
                "Smoke cleanup：仅验证重启恢复流程，没有执行外部操作。",
            )
            if reopened.list_unfinished_attempts(task["id"]):
                raise RuntimeError("恢复验收清理后仍存在未结束尝试")
            return {
                "name": "Task restart recovery",
                "status": "ok",
                "detail": "独立 Python 进程成功读取上次进程遗留的 running 尝试；只读检查未自动重试；模拟主人审阅、一次性授权消费和安全收尾均通过。",
            }
    except Exception as exc:
        return {
            "name": "Task restart recovery", "status": "error",
            "detail": f"{type(exc).__name__}: {str(exc)[:300]}",
        }

def run_smoke(
    *, include_browser: bool = False, include_desktop: bool = True,
    include_recovery: bool = False,
) -> dict[str, Any]:
    checks = []
    if include_desktop:
        checks.append(check_desktop_shell())
    if include_browser:
        checks.append(check_browser())
    if include_recovery:
        checks.append(check_task_restart_recovery())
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
    lines.append("本测试使用临时浏览器配置和仅绑定 127.0.0.1 的离线页面，不使用主人浏览器配置，也不访问外网。")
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
        help="also run the isolated offline Chromium workflow (desktop check runs first)",
    )
    parser.add_argument(
        "--browser-only", action="store_true",
        help="run only the offline Chromium workflow in a separate process from Tk",
    )
    parser.add_argument(
        "--recovery-only", action="store_true",
        help="run only the persisted task restart/recovery check",
    )
    args = parser.parse_args()
    report = run_smoke(
        include_browser=args.browser or args.browser_only,
        include_desktop=not (args.browser_only or args.recovery_only),
        include_recovery=args.recovery_only,
    )
    print(format_report(report))
    return 1 if report["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
