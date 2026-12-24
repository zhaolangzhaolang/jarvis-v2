"""Windows owner review panel for staged document deliveries."""
from __future__ import annotations

import json
from typing import Any

from .document_delivery import (
    execute_approved_document_delivery,
    list_pending_document_deliveries,
    reject_pending_document_delivery,
)


def format_pending_document_delivery(item: dict) -> str:
    """Show the complete staged diff and the exact approval target to the owner."""
    task = item.get("task_context") if isinstance(item.get("task_context"), dict) else None
    lines = [
        "DOCUMENT DELIVERY / OWNER REVIEW",
        f"PATH: {str(item.get('path', ''))[:300]}",
        f"OPERATION: {str(item.get('operation', 'unknown'))[:20]}",
        f"CURRENT SHA-256: {str(item.get('current_sha256') or 'NEW FILE')[:64]}",
        f"PROPOSED SHA-256: {str(item.get('proposed_sha256', ''))[:64]}",
        f"APPROVAL ID: {str(item.get('approval_id', ''))[:80]}",
    ]
    if task:
        lines.append(
            f"TASK: {str(task.get('task_id', ''))[:100]} / STEP {task.get('step_index', '?')}"
        )
    lines.extend(["", "COMPLETE DOCUMENT DIFF", str(item.get("diff", ""))])
    return "\n".join(lines)


def format_document_delivery_result(result: dict) -> str:
    """Summarize approval outcome without overstating semantic validation."""
    lines = [
        f"STATUS: {str(result.get('status', 'unknown'))}",
        f"PATH: {str(result.get('path', ''))[:300]}",
        f"WRITE PERFORMED: {result.get('write_performed') is True}",
        f"POST-WRITE HASH: {str(result.get('verified_sha256') or 'not verified')[:64]}",
        "CODE TESTS: not scheduled",
        "SEMANTIC / FACTUAL VALIDATION: not performed",
    ]
    if result.get("task_context"):
        lines.append(f"TASK EVIDENCE RECORDED: {result.get('task_evidence_recorded') is True}")
        if result.get("task_evidence_error"):
            lines.append(f"TASK EVIDENCE ERROR: {str(result['task_evidence_error'])[:300]}")
    if result.get("error"):
        lines.append(f"ERROR: {str(result['error'])[:500]}")
    if result.get("next_step"):
        lines.extend(["", str(result["next_step"])[:800]])
    return "\n".join(lines)


class DocumentDeliveryPanel:
    """A local Tk panel; nothing is written until the owner confirms a selected diff."""

    def __init__(self, root: Any, tools: Any) -> None:
        self.root = root
        self.tools = tools
        self.window = None
        self._tk = None
        self._tree = None
        self._preview = None
        self._items: dict[str, dict] = {}

    def open(self) -> None:
        import tkinter as tk
        from tkinter import scrolledtext, ttk

        if self.window is not None:
            try:
                if self.window.winfo_exists():
                    self.window.deiconify()
                    self.window.lift()
                    return
            except tk.TclError:
                pass
        self._tk = tk
        self.window = tk.Toplevel(self.root)
        self.window.title("JARVIS / DOCUMENT DELIVERY APPROVAL")
        self.window.geometry("1120x720")
        self.window.minsize(760, 500)
        self.window.transient(self.root)

        shell = ttk.Frame(self.window, padding=12)
        shell.pack(fill="both", expand=True)
        ttk.Label(
            shell,
            text="DOCUMENT DELIVERY / OWNER APPROVAL",
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w", pady=(0, 8))
        ttk.Label(
            shell,
            text="先审阅完整 diff。只有点击“批准并写入”并再次确认后，JARVIS 才会写入文件；不会运行代码测试。",
        ).pack(anchor="w", pady=(0, 10))

        body = ttk.Frame(shell)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body, width=360)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
        self._tree = ttk.Treeview(
            left, columns=("operation", "approval"), show="tree headings",
            selectmode="browse", height=18,
        )
        self._tree.heading("#0", text="待审阅文档")
        self._tree.heading("operation", text="操作")
        self._tree.heading("approval", text="授权码")
        self._tree.column("#0", width=190, stretch=True)
        self._tree.column("operation", width=70, stretch=False)
        self._tree.column("approval", width=90, stretch=False)
        self._tree.pack(fill="both", expand=True)
        self._tree.bind("<<TreeviewSelect>>", self._show_selected)

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)
        self._preview = scrolledtext.ScrolledText(
            right, wrap="word", font=("Consolas", 9), undo=False,
        )
        self._preview.pack(fill="both", expand=True)
        self._preview.insert("1.0", "没有待审阅的文档提案。")
        self._preview.configure(state="disabled")

        controls = ttk.Frame(shell)
        controls.pack(fill="x", pady=(10, 0))
        ttk.Button(controls, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(
            controls, text="批准并写入", command=self._approve_selected,
        ).pack(side="left", padx=8)
        ttk.Button(
            controls, text="拒绝此提案", command=self._reject_selected,
        ).pack(side="left")
        ttk.Button(
            controls, text="关闭", command=self.close,
        ).pack(side="right")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def close(self) -> None:
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass
        self.window = None
        self._tree = None
        self._preview = None

    def refresh(self) -> None:
        if self.window is None or self._tree is None:
            return
        for child in self._tree.get_children():
            self._tree.delete(child)
        self._items = {}
        try:
            items = list_pending_document_deliveries()
        except (OSError, ValueError, RuntimeError) as exc:
            self._set_preview(f"读取待审阅文档失败：{type(exc).__name__}: {exc}")
            return
        for item in items:
            approval_id = item.get("approval_id")
            if not isinstance(approval_id, str) or not approval_id:
                continue
            self._items[approval_id] = item
            self._tree.insert(
                "", "end", iid=approval_id,
                text=str(item.get("path", ""))[:180],
                values=(
                    str(item.get("operation", ""))[:20],
                    approval_id[:8],
                ),
            )
        if not items:
            self._set_preview("没有待审阅的文档提案。\n\n新文档提案生成后会出现在这里。")
        else:
            self._set_preview("请选择左侧文档，右侧将显示完整差异。批准前请核对路径、内容和 SHA-256。")

    def _set_preview(self, value: str) -> None:
        if self._preview is None:
            return
        self._preview.configure(state="normal")
        self._preview.delete("1.0", "end")
        self._preview.insert("1.0", value)
        self._preview.configure(state="disabled")

    def _selected_item(self) -> dict | None:
        if self._tree is None:
            return None
        selected = self._tree.selection()
        if not selected:
            return None
        return self._items.get(selected[0])

    def _show_selected(self, _event: Any = None) -> None:
        item = self._selected_item()
        if item is not None:
            self._set_preview(format_pending_document_delivery(item))

    def _approve_selected(self) -> None:
        from tkinter import messagebox

        item = self._selected_item()
        if item is None:
            messagebox.showinfo("JARVIS", "请先选择一个待审阅文档。", parent=self.window)
            return
        path = str(item.get("path", ""))
        operation = str(item.get("operation", "document"))
        digest = str(item.get("proposed_sha256", ""))
        if not messagebox.askyesno(
            "确认批准文档写入",
            f"操作：{operation}\n路径：{path}\n提议 SHA-256：{digest}\n\n"
            "我已审阅右侧完整 diff，并明确批准这一次文档写入。继续？",
            parent=self.window,
        ):
            return
        task_context = item.get("task_context")
        if isinstance(task_context, dict):
            try:
                self.tools.task_store.validate_document_delivery_target(
                    task_context.get("task_id"),
                    task_context.get("step_index"),
                    task_context.get("attempt_id"),
                )
            except (ValueError, OSError) as exc:
                self._set_preview(
                    f"当前任务执行尝试尚不能接收文档交付：{type(exc).__name__}: {exc}\n"
                    "审批未消费，文件未写入。请等待当前尝试报告，或检查任务是否已重置。"
                )
                return
        try:
            result = json.loads(execute_approved_document_delivery(item["approval_id"]))
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            self._set_preview(f"文档批准执行失败：{type(exc).__name__}: {exc}")
            self.refresh()
            return
        if result.get("status") == "delivered" and isinstance(result.get("task_context"), dict):
            context = result["task_context"]
            try:
                self.tools.task_store.record_document_delivery_result(
                    context.get("task_id"),
                    context.get("step_index"),
                    context.get("attempt_id"),
                    result,
                )
                result["task_evidence_recorded"] = True
            except (ValueError, OSError) as exc:
                result["task_evidence_recorded"] = False
                result["task_evidence_error"] = f"{type(exc).__name__}: {exc}"
        self.refresh()
        self._set_preview(format_document_delivery_result(result))

    def _reject_selected(self) -> None:
        from tkinter import messagebox

        item = self._selected_item()
        if item is None:
            messagebox.showinfo("JARVIS", "请先选择一个待拒绝提案。", parent=self.window)
            return
        if not messagebox.askyesno(
            "拒绝文档提案",
            f"确定丢弃文档提案 {item.get('path', '')}？不会写入任何文件。",
            parent=self.window,
        ):
            return
        reject_pending_document_delivery(item["approval_id"])
        self.refresh()
