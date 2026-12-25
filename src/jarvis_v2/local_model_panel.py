"""Desktop editor for the local Ollama preset."""
from __future__ import annotations

from .local_model_config import default_preset, load_preset, save_preset


def open_local_model_panel(parent) -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    try:
        model, port = load_preset() or default_preset()
    except (OSError, ValueError) as exc:
        messagebox.showerror("本地模型", f"读取配置失败：{exc}", parent=parent)
        return

    window = tk.Toplevel(parent)
    window.title("本地模型配置")
    window.transient(parent)
    frame = ttk.Frame(window, padding=18)
    frame.pack(fill="both", expand=True)
    model_value = tk.StringVar(value=model)
    port_value = tk.StringVar(value=str(port))
    ttk.Label(frame, text="Ollama 模型名称").grid(row=0, column=0, sticky="w", pady=5)
    ttk.Entry(frame, textvariable=model_value, width=32).grid(row=0, column=1, padx=8)
    ttk.Label(frame, text="本地端口").grid(row=1, column=0, sticky="w", pady=5)
    ttk.Entry(frame, textvariable=port_value, width=12).grid(row=1, column=1, sticky="w", padx=8)
    ttk.Label(frame, text="先安装并启动 Ollama，下载所选模型。保存后重启 JARVIS 生效。\n"
                           "已设置的 JARVIS_MODEL_BASE_URL 或 JARVIS_MODEL_NAME 环境变量优先。",
              wraplength=440).grid(row=2, column=0, columnspan=2, sticky="w", pady=12)

    def save() -> None:
        try:
            save_preset(model_value.get(), int(port_value.get()))
        except (OSError, ValueError) as exc:
            messagebox.showerror("本地模型", f"保存失败：{exc}", parent=window)
            return
        messagebox.showinfo("本地模型", "配置已保存，请重启 JARVIS。", parent=window)
        window.destroy()

    ttk.Button(frame, text="保存配置", command=save).grid(row=3, column=0, sticky="w")
    ttk.Button(frame, text="关闭", command=window.destroy).grid(row=3, column=1, sticky="e")
