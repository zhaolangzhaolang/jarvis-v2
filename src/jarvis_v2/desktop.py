"""Windows-friendly desktop chat shell for JARVIS V2.

Tkinter is imported only when the desktop application is launched so the
core package remains usable on headless systems.
"""
from __future__ import annotations

import queue
import threading
from typing import Any

from . import __version__
from .app import ask_jarvis
from .brain import Brain
from .evolution import Evolution
from .memory import Memory
from .tasks import TaskStore
from .tools import ToolRegistry


def startup_message(brain: Any, memory: Any) -> str:
    """Return concise, actionable runtime information for the desktop header."""
    lines = [
        f"JARVIS V2 v{__version__}",
        f"运行模式：{brain.status()}",
        f"长期记忆：{memory.path}",
    ]
    if not brain.is_configured:
        lines.extend([
            "",
            "当前处于本地演示模式。配置兼容 Chat Completions 服务后即可启用真实对话。",
            "PowerShell 示例：",
            '$env:JARVIS_MODEL_BASE_URL="https://your-provider.example/v1"',
            '$env:JARVIS_MODEL_NAME="your-model"',
            '$env:JARVIS_MODEL_API_KEY="your-key"',
            "配置只从环境变量读取；JARVIS 不会自动选择供应商或发起模型请求。",
        ])
    return "\n".join(lines)


def create_runtime():
    """Create the same persistent brain, memory and local tool registry as CLI."""
    brain = Brain()
    memory = Memory()
    task_store = TaskStore()
    tools = ToolRegistry(memory=memory, task_store=task_store)
    return brain, memory, tools


class JarvisDesktop:
    """Small native desktop shell; model/tool work runs off the Tk event loop."""

    def __init__(self, root: Any, brain: Any, memory: Any, tools: Any):
        import tkinter as tk
        from tkinter import scrolledtext, ttk

        self.root = root
        self.brain = brain
        self.memory = memory
        self.tools = tools
        self._tk = tk
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._busy = False
        self._closed = False

        root.title("JARVIS V2")
        root.geometry("920x680")
        root.minsize(640, 480)
        root.configure(bg="#111827")

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Jarvis.TFrame", background="#111827")
        style.configure("Jarvis.TLabel", background="#111827", foreground="#d1d5db")
        style.configure(
            "Jarvis.TButton", padding=(16, 9), background="#2563eb",
            foreground="#ffffff",
        )
        style.map("Jarvis.TButton", background=[("active", "#1d4ed8")])

        shell = ttk.Frame(root, style="Jarvis.TFrame", padding=18)
        shell.pack(fill="both", expand=True)
        header = ttk.Frame(shell, style="Jarvis.TFrame")
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(
            header, text="JARVIS", font=("Segoe UI Semibold", 20),
            style="Jarvis.TLabel",
        ).pack(side="left")
        ttk.Label(
            header, text="PRIVATE INTELLIGENCE", font=("Segoe UI", 9),
            style="Jarvis.TLabel",
        ).pack(side="left", padx=(12, 0), pady=(8, 0))
        self.status = ttk.Label(
            shell, text=startup_message(brain, memory),
            style="Jarvis.TLabel", justify="left",
        )
        self.status.pack(fill="x", pady=(0, 14))

        self.transcript = scrolledtext.ScrolledText(
            shell, wrap="word", state="disabled", height=20,
            bg="#0b1220", fg="#e5e7eb", insertbackground="#ffffff",
            relief="flat", borderwidth=0, padx=14, pady=14,
            font=("Segoe UI", 10),
        )
        self.transcript.pack(fill="both", expand=True)
        self.transcript.tag_configure("owner", foreground="#93c5fd", spacing1=10)
        self.transcript.tag_configure("jarvis", foreground="#86efac", spacing1=10)
        self.transcript.tag_configure("system", foreground="#9ca3af", spacing1=8)
        self._append("system", "会话已就绪。直接输入问题即可；对话会保存到本地长期记忆。")

        composer = ttk.Frame(shell, style="Jarvis.TFrame")
        composer.pack(fill="x", pady=(12, 0))
        self.input = tk.Entry(
            composer, font=("Segoe UI", 11), relief="flat",
            bg="#1f2937", fg="#f9fafb", insertbackground="#ffffff",
        )
        self.input.pack(side="left", fill="x", expand=True, ipady=12, padx=(0, 10))
        self.send_button = ttk.Button(
            composer, text="发送", style="Jarvis.TButton", command=self.send,
        )
        self.send_button.pack(side="right")
        self.input.bind("<Return>", self._on_return)
        self.input.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._poll_queue()

    def _append(self, speaker: str, message: str) -> None:
        self.transcript.configure(state="normal")
        labels = {"owner": "主人", "jarvis": "JARVIS", "system": "系统"}
        self.transcript.insert("end", f"{labels.get(speaker, speaker)}\n", speaker)
        self.transcript.insert("end", message.rstrip() + "\n\n")
        self.transcript.configure(state="disabled")
        self.transcript.see("end")

    def _on_return(self, _event: Any):
        self.send()
        return "break"

    def send(self) -> None:
        if self._busy:
            return
        message = self.input.get().strip()
        if not message:
            return
        self.input.delete(0, "end")
        self._append("owner", message)
        self._busy = True
        self.send_button.configure(state="disabled")
        self.status.configure(text="JARVIS 正在思考并按需调用本地工具…")

        def work() -> None:
            try:
                answer = ask_jarvis(self.brain, self.memory, self.tools, message)
                self._queue.put(("answer", answer or "（没有收到文本回复）"))
            except Exception as exc:
                self._queue.put(("error", f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=work, name="jarvis-chat", daemon=True).start()

    def _poll_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, value = self._queue.get_nowait()
                self._append("jarvis" if kind == "answer" else "system", value)
                self._busy = False
                self.send_button.configure(state="normal")
                self.status.configure(text=f"运行模式：{self.brain.status()}  |  记忆：{self.memory.path}")
                self.input.focus_set()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def close(self) -> None:
        self._closed = True
        self.root.destroy()


def main() -> None:
    try:
        brain, memory, tools = create_runtime()
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"JARVIS 桌面端启动失败：{exc}")
        print("请检查模型环境变量、JARVIS_HOME 目录及读写权限。")
        return

    try:
        import tkinter as tk
    except ImportError:
        print("当前 Python 未包含 Tkinter。Windows 官方 Python 安装通常自带 Tkinter，请修复或重新安装 Python 后重试。")
        return

    root = tk.Tk()
    JarvisDesktop(root, brain, memory, tools)
    root.mainloop()


if __name__ == "__main__":
    main()
