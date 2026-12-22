"""Read-only access to a configured project workspace."""
from __future__ import annotations
import os
from pathlib import Path

IGNORED_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build"}
MAX_FILE_BYTES = 256_000
MAX_RESULTS = 80

def workspace_root() -> Path:
    configured = os.getenv("JARVIS_WORKSPACE", "").strip()
    root = Path(configured or Path.cwd()).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"工作区目录不存在：{root}")
    return root

def _resolve_file(relative_path: str) -> tuple[Path, Path]:
    if not relative_path or Path(relative_path).is_absolute():
        raise ValueError("请提供工作区内的相对文件路径")
    root = workspace_root()
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("不能访问工作区之外的文件") from None
    if not target.is_file():
        raise ValueError("文件不存在或不是普通文件")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"文件过大（上限 {MAX_FILE_BYTES} 字节）")
    return root, target

def read_workspace_file(relative_path: str) -> str:
    _, target = _resolve_file(relative_path)
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ValueError("暂不支持读取非 UTF-8 文本或二进制文件") from None

def describe_workspace() -> str:
    root = workspace_root()
    entries = []
    for path in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if path.name in IGNORED_DIRS or path.name.startswith("."):
            continue
        entries.append(path.name + ("/" if path.is_dir() else ""))
    shown = entries[:MAX_RESULTS]
    suffix = f"\n……另有 {len(entries) - len(shown)} 项未显示" if len(entries) > len(shown) else ""
    return f"工作区：{root}\n顶层项目：\n" + ("\n".join(shown) or "（空）") + suffix

def search_workspace(keyword: str) -> str:
    term = keyword.strip()
    if len(term) < 2:
        raise ValueError("搜索关键词至少需要 2 个字符")
    root = workspace_root()
    matches = []
    scanned = 0
    for current, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in IGNORED_DIRS and not name.startswith(".")]
        for filename in files:
            path = Path(current) / filename
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            scanned += 1
            for line_no, line in enumerate(content.splitlines(), 1):
                if term.casefold() in line.casefold():
                    rel = path.relative_to(root).as_posix()
                    matches.append(f"{rel}:{line_no}: {line.strip()[:240]}")
                    if len(matches) >= MAX_RESULTS:
                        return f"匹配结果（最多显示 {MAX_RESULTS} 条）：\n" + "\n".join(matches)
    return f"搜索完成，检查文本文件 {scanned} 个。\n" + ("\n".join(matches) if matches else "没有找到匹配内容。")
