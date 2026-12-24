"""Allowlisted Windows desktop application launching."""
from __future__ import annotations

import os
import subprocess


_APPLICATIONS = {
    "notepad": {
        "name": "记事本",
        "description": "打开 Windows 记事本。",
        "command": ("notepad.exe",),
    },
    "calculator": {
        "name": "计算器",
        "description": "打开 Windows 计算器。",
        "command": ("calc.exe",),
    },
    "file_explorer": {
        "name": "文件资源管理器",
        "description": "打开 Windows 文件资源管理器。",
        "command": ("explorer.exe",),
    },
    "paint": {
        "name": "画图",
        "description": "打开 Windows 画图。",
        "command": ("mspaint.exe",),
    },
    "task_manager": {
        "name": "任务管理器",
        "description": "打开 Windows 任务管理器。",
        "command": ("taskmgr.exe",),
    },
    "terminal": {
        "name": "Windows Terminal",
        "description": "打开 Windows Terminal（若已安装）。",
        "command": ("wt.exe",),
    },
}


def list_applications() -> dict:
    """List the fixed set of applications JARVIS is allowed to launch."""
    return {
        "platform": "windows",
        "supported_on_current_platform": os.name == "nt",
        "applications": [
            {
                "id": app_id,
                "name": item["name"],
                "description": item["description"],
            }
            for app_id, item in _APPLICATIONS.items()
        ],
    }


def launch_application(app_id: str) -> str:
    """Launch one allowlisted Windows app without a shell or caller-supplied command."""
    if not isinstance(app_id, str) or not app_id.strip():
        raise ValueError("必须提供应用程序 ID")
    app_id = app_id.strip().casefold()
    item = _APPLICATIONS.get(app_id)
    if item is None:
        raise ValueError(
            "不支持该应用；请先调用 list_applications 查看允许启动的应用 ID"
        )
    if os.name != "nt":
        raise RuntimeError("当前系统不是 Windows；此应用启动能力仅支持 Windows。")
    try:
        subprocess.Popen(list(item["command"]), shell=False, close_fds=True)
    except OSError as exc:
        raise RuntimeError(
            f"启动 {item['name']} 失败：{type(exc).__name__}: {exc}"
        ) from exc
    return f"已向 Windows 提交启动请求：{item['name']}。请检查桌面确认应用是否成功打开。"
