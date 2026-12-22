"""Evolution starts with proposals; it never self-deploys code."""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path


class Evolution:
    def __init__(self) -> None:
        root = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()
        self.proposals = root / "proposals"
        self.proposals.mkdir(parents=True, exist_ok=True)

    def propose(self, goal: str) -> Path:
        if not goal.strip():
            raise ValueError("请描述希望增加的能力")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        slug = re.sub(r"[^a-zA-Z0-9一-龥]+", "-", goal.strip())[:36].strip("-") or "capability"
        path = self.proposals / f"{stamp}-{slug}.md"
        path.write_text(
            "# JARVIS V2 升级提案\n\n"
            f"- 创建时间：{stamp}\n- 状态：待主人审阅\n\n"
            f"## 目标\n{goal.strip()}\n\n"
            "## 下一步\n"
            "1. 分析现有架构和依赖。\n"
            "2. 拆分最小实现任务。\n"
            "3. 编写实现与针对性测试。\n"
            "4. 在隔离环境验证并提供变更摘要。\n"
            "5. 等待主人批准后再部署；保留备份和回滚方案。\n",
            encoding="utf-8",
        )
        return path
