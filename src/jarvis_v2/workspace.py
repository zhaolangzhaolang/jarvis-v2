"""Workspace access with bounded reads and explicit, backed-up writes."""
from __future__ import annotations
import difflib, hashlib, json, os, tempfile
from datetime import datetime, timezone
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

def inspect_workspace_file(relative_path: str) -> str:
    """Return file content together with the exact digest required for safe edits."""
    _, target = _resolve_file(relative_path)
    data = target.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("暂不支持读取非 UTF-8 文本或二进制文件") from None
    digest = hashlib.sha256(data).hexdigest()
    return f"文件：{relative_path}\nSHA-256：{digest}\n--- 文件内容开始 ---\n{text}\n--- 文件内容结束 ---"

def preview_workspace_file_change(relative_path: str, content: str, expected_sha256: str) -> str:
    """Preview a proposed edit against the exact current file without writing anything."""
    if not isinstance(content, str):
        raise ValueError("文件内容必须是文本")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError(f"新文件内容超过 {MAX_FILE_BYTES} 字节上限")
    if not isinstance(expected_sha256, str) or len(expected_sha256) != 64 or any(
        char not in "0123456789abcdefABCDEF" for char in expected_sha256
    ):
        raise ValueError("expected_sha256 必须是 64 位十六进制 SHA-256")
    root = workspace_root()
    raw = Path(relative_path)
    if not relative_path or raw.is_absolute() or any(part in {"", ".", ".."} for part in raw.parts):
        raise ValueError("仅允许工作区内的规范相对路径")
    if any(part.startswith(".") or part in IGNORED_DIRS for part in raw.parts):
        raise ValueError("不允许预览隐藏目录或依赖/构建目录中的文件")
    candidate = root / raw
    if any(root.joinpath(*raw.parts[:index]).is_symlink() for index in range(1, len(raw.parts) + 1)):
        raise ValueError("不允许通过符号链接访问文件")
    target = candidate.resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("不能访问工作区之外的文件") from None
    if target.is_symlink() or not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("只允许预览已存在且大小合规的普通文件")
    original = target.read_bytes()
    try:
        old_text = original.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("仅支持预览 UTF-8 文本文件") from None
    current_digest = hashlib.sha256(original).hexdigest()
    if current_digest.lower() != expected_sha256.lower():
        raise ValueError(f"文件已变化；请重新 inspect_file。当前 SHA-256：{current_digest}")
    diff = "".join(difflib.unified_diff(
        old_text.splitlines(keepends=True),
        content.splitlines(keepends=True),
        fromfile=f"a/{raw.as_posix()}",
        tofile=f"b/{raw.as_posix()}",
    ))
    result = {
        "status": "preview_ready",
        "path": raw.as_posix(),
        "current_sha256": current_digest,
        "proposed_sha256": hashlib.sha256(encoded).hexdigest(),
        "changed": old_text != content,
        "diff": diff[:MAX_FILE_BYTES],
        "approval_required": True,
        "write_performed": False,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def _resolve_new_file_target(relative_path: str) -> tuple[Path, Path]:
    """Resolve a new file path without creating directories or following symlinks."""
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("请提供新文件的工作区相对路径")
    root = workspace_root()
    raw = Path(relative_path)
    if raw.is_absolute() or any(part in {"", ".", ".."} for part in raw.parts):
        raise ValueError("仅允许工作区内的规范相对路径")
    if any(part.startswith(".") or part in IGNORED_DIRS for part in raw.parts):
        raise ValueError("不允许在隐藏目录或依赖/构建目录中创建文件")
    current = root
    for part in raw.parts[:-1]:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            raise ValueError("新文件的父目录必须已存在且不能是符号链接")
    target = current / raw.parts[-1]
    if target.is_symlink() or target.exists():
        raise ValueError("目标路径已存在；新文件提案不能覆盖现有文件")
    return root, target


def preview_workspace_file_creation(relative_path: str, content: str) -> str:
    """Build a read-only new-file diff; parent directories must already exist."""
    if not isinstance(content, str):
        raise ValueError("文件内容必须是文本")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError(f"新文件内容超过 {MAX_FILE_BYTES} 字节上限")
    root, target = _resolve_new_file_target(relative_path)
    raw = target.relative_to(root).as_posix()
    diff = "".join(difflib.unified_diff(
        [], content.splitlines(keepends=True),
        fromfile="/dev/null", tofile=f"b/{raw}",
    ))
    return json.dumps({
        "status": "preview_ready",
        "operation": "create",
        "path": raw,
        "current_sha256": None,
        "proposed_sha256": hashlib.sha256(encoded).hexdigest(),
        "changed": bool(content),
        "diff": diff[:MAX_FILE_BYTES],
        "approval_required": True,
        "write_performed": False,
    }, ensure_ascii=False, indent=2)


def create_workspace_file(relative_path: str, content: str) -> str:
    """Create exactly one new UTF-8 file exclusively without overwriting any path."""
    if not isinstance(content, str):
        raise ValueError("文件内容必须是文本")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError(f"新文件内容超过 {MAX_FILE_BYTES} 字节上限")
    root, target = _resolve_new_file_target(relative_path)
    descriptor = None
    created = False
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        created = True
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = None
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        if descriptor is not None:
            os.close(descriptor)
        if created:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
        raise
    digest = hashlib.sha256(encoded).hexdigest()
    return (
        f"已新建：{target.relative_to(root).as_posix()}\n"
        f"备份：无（新文件，不存在原始内容）\n"
        f"新文件 SHA-256：{digest}"
    )


def write_workspace_file(relative_path: str, content: str, expected_sha256: str) -> str:
    """Replace one existing workspace text file after hash check and backup."""
    if not isinstance(content, str):
        raise ValueError("文件内容必须是文本")
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError(f"新文件内容超过 {MAX_FILE_BYTES} 字节上限")
    root = workspace_root()
    raw = Path(relative_path)
    if not relative_path or raw.is_absolute() or any(part in {"", ".", ".."} for part in raw.parts):
        raise ValueError("仅允许工作区内的规范相对路径")
    if any(part.startswith(".") or part in IGNORED_DIRS for part in raw.parts):
        raise ValueError("不允许修改隐藏目录或依赖/构建目录中的文件")
    candidate = root / raw
    if any((root.joinpath(*raw.parts[:index])).is_symlink() for index in range(1, len(raw.parts) + 1)):
        raise ValueError("不允许通过符号链接修改文件")
    target = candidate.resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("不能修改工作区之外的文件") from None
    if target.is_symlink() or not target.is_file():
        raise ValueError("只允许修改已存在的普通文件；不支持符号链接或新建文件")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("原文件超过可修改大小上限")
    try:
        original = target.read_bytes()
        original.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise ValueError("仅支持修改可读取的 UTF-8 文本文件") from None
    digest = hashlib.sha256(original).hexdigest()
    if not expected_sha256 or digest.lower() != expected_sha256.lower():
        raise ValueError(f"原文件已变化或缺少正确校验值；当前 SHA-256：{digest}")
    backup_root = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser() / "backups"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = backup_root / stamp / raw
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(original)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=target.parent, delete=False) as handle:
            temp_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    except Exception:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
        raise
    return f"已修改：{raw.as_posix()}\n备份：{backup}\n原文件 SHA-256：{digest}\n新文件 SHA-256：{hashlib.sha256(content.encode('utf-8')).hexdigest()}"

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
    matches, scanned = [], 0
    unreadable_files = 0
    non_utf8_files = 0
    skipped_symlinks = 0
    traversal_errors: list[str] = []

    def record_walk_error(error: OSError) -> None:
        traversal_errors.append(type(error).__name__)

    for current, dirs, files in os.walk(root, onerror=record_walk_error):
        current_path = Path(current)
        dirs[:] = [
            name for name in dirs
            if name not in IGNORED_DIRS
            and not name.startswith(".")
            and not (current_path / name).is_symlink()
        ]
        for filename in files:
            path = current_path / filename
            if path.is_symlink():
                skipped_symlinks += 1
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                non_utf8_files += 1
                continue
            except OSError:
                unreadable_files += 1
                continue
            scanned += 1
            for line_no, line in enumerate(content.splitlines(), 1):
                if term.casefold() in line.casefold():
                    matches.append(f"{path.relative_to(root).as_posix()}:{line_no}: {line.strip()[:240]}")
                    if len(matches) >= MAX_RESULTS:
                        summary = (
                            f"搜索已达到 {MAX_RESULTS} 条结果上限，后续文件未继续扫描；"
                            "当前结果不完整。"
                        )
                        return summary + "\n" + "\n".join(matches)

    incomplete = unreadable_files > 0 or bool(traversal_errors)
    if incomplete:
        summary = (
            f"搜索部分完成，结果可能不完整。检查文本文件 {scanned} 个；"
            f"读取失败文件 {unreadable_files} 个；无法遍历目录 {len(traversal_errors)} 个。"
        )
    else:
        summary = f"搜索完成，检查文本文件 {scanned} 个。"
    if non_utf8_files:
        summary += f" 跳过非 UTF-8/二进制文件 {non_utf8_files} 个。"
    if skipped_symlinks:
        summary += f" 跳过符号链接文件 {skipped_symlinks} 个。"
    return summary + "\n" + ("\n".join(matches) if matches else "没有找到匹配内容。")
