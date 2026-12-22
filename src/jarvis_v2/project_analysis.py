"""Lightweight structural analysis of a Python project."""
from __future__ import annotations

import ast
import os
from pathlib import Path

IGNORED = {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build"}
MAX_PYTHON_FILES = 300
MAX_FILE_BYTES = 256_000


def analyze_project() -> str:
    root = Path(os.getenv("JARVIS_WORKSPACE", "").strip() or Path.cwd()).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"工作区目录不存在：{root}")

    python_files: list[Path] = []
    other_files: list[str] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORED and not d.startswith(".")]
        for filename in files:
            path = Path(current) / filename
            relative = path.relative_to(root).as_posix()
            if filename.endswith(".py"):
                python_files.append(path)
            elif filename.lower() in {"readme.md", "pyproject.toml", "requirements.txt", "setup.py"}:
                other_files.append(relative)

    python_files.sort()
    if len(python_files) > MAX_PYTHON_FILES:
        python_files = python_files[:MAX_PYTHON_FILES]

    modules: list[str] = []
    imports: dict[str, set[str]] = {}
    symbols: list[str] = []
    issues: list[str] = []
    todo: list[str] = []
    for path in python_files:
        relative = path.relative_to(root).as_posix()
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                issues.append(f"{relative}: 文件超过分析大小限制，跳过")
                continue
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            issues.append(f"{relative}: 无法按 UTF-8 读取")
            continue
        modules.append(relative)
        try:
            tree = ast.parse(source, filename=relative)
        except SyntaxError as exc:
            issues.append(f"{relative}:{exc.lineno or 1}: Python 语法错误：{exc.msg}")
            continue
        names = []
        dependencies = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name not in names:
                names.append(node.name)
            elif isinstance(node, ast.Import):
                dependencies.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                dependencies.add(node.module.split(".")[0])
        if names:
            symbols.append(f"{relative}: " + ", ".join(names[:12]))
        if dependencies:
            imports[relative] = dependencies
        for line_no, line in enumerate(source.splitlines(), 1):
            if any(marker in line for marker in ("TODO", "FIXME", "XXX")):
                todo.append(f"{relative}:{line_no}: {line.strip()[:160]}")

    lines = [
        f"项目结构分析：{root}",
        f"Python 文件：{len(modules)}（最多分析 {MAX_PYTHON_FILES} 个）",
        "项目配置/说明：" + (", ".join(sorted(set(other_files))) or "未发现常见配置或 README"),
        "",
        "Python 模块：",
    ]
    lines.extend(f"- {name}" for name in modules[:100])
    lines.extend(["", "主要类/函数："])
    lines.extend(f"- {item}" for item in symbols[:60] or ["未发现"])
    lines.extend(["", "模块导入关系（按文件列出外部/内部顶层模块名）："])
    lines.extend(f"- {name} -> {', '.join(sorted(deps))}" for name, deps in list(imports.items())[:60])
    lines.extend(["", "初步问题："])
    lines.extend(f"- {item}" for item in issues[:30] or ["未发现 Python 语法错误或读取问题"])
    lines.extend(["", "待办标记："])
    lines.extend(f"- {item}" for item in todo[:30] or ["未发现 TODO/FIXME/XXX"])
    if len(todo) > 30:
        lines.append(f"- 另有 {len(todo) - 30} 条未显示")
    lines.extend(["", "说明：这是静态结构扫描，不代表运行测试、验证依赖或证明代码正确。"])
    return "\n".join(lines)
