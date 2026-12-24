"""Write explicitly requested text to the local desktop clipboard."""
from __future__ import annotations

_MAX_CLIPBOARD_CHARS = 100_000


def copy_to_clipboard(text: str) -> str:
    """Copy text to the current desktop clipboard without logging its contents."""
    if not isinstance(text, str):
        raise ValueError("复制内容必须是文本")
    if not text:
        raise ValueError("复制内容不能为空")
    if len(text) > _MAX_CLIPBOARD_CHARS:
        raise ValueError(f"复制内容不能超过 {_MAX_CLIPBOARD_CHARS} 个字符")
    try:
        import tkinter
    except ImportError as exc:
        raise RuntimeError("当前 Python 环境未安装 Tk 支持，无法访问桌面剪贴板。") from exc
    root = None
    try:
        root = tkinter.Tk(className="JarvisClipboard")
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
    except tkinter.TclError as exc:
        raise RuntimeError(f"剪贴板写入失败：{type(exc).__name__}: {exc}") from exc
    finally:
        if root is not None:
            try:
                root.destroy()
            except tkinter.TclError:
                pass
    return f"已将 {len(text)} 个字符复制到本机剪贴板。未保存或记录复制内容。"
