"""Evolution starts with proposals; it never self-deploys code."""
from __future__ import annotations
import os, re
from datetime import datetime, timezone
from pathlib import Path

class Evolution:
    def __init__(self) -> None:
        root = Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()
        self.proposals = root / "proposals"
        self.proposals.mkdir(parents=True, exist_ok=True)

    def _save(self, title: str, body: str) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        slug = re.sub(r"[^a-zA-Z0-9一-龥]+", "-", title.strip())[:36].strip("-") or "capability"
        path = self.proposals / f"{stamp}-{slug}.md"
        path.write_text(f"# {title}\n\n- 创建时间（UTC）：{stamp}\n- 状态：待主人审阅\n\n{body.rstrip()}\n", encoding="utf-8")
        return path

    def propose(self, goal: str, context: str = "") -> Path:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("请描述希望增加的能力")
        if not isinstance(context, str):
            raise ValueError("提案参考信息必须是文本")
        context_section = (
            "\n\n## 触发背景与参考信息（仅供调查，不构成验证结论）\n"
            + context.strip()[:7000]
            if context.strip() else ""
        )
        body = (
            f"## 目标\n{goal.strip()}\n"
            + context_section
            + "\n\n## 下一步\n"
            "1. 分析现有架构和依赖，确认当前版本是否仍缺少该能力。\n"
            "2. 拆分最小实现任务，明确输入、输出和失败处理。\n"
            "3. 编写实现与针对性测试，优先确保 Windows 可用。\n"
            "4. 在隔离环境验证并提供变更摘要。\n"
            "5. 等待主人审阅和批准后再部署；不得自动安装插件、连接外部账户或执行外部操作。"
        )
        return self._save("JARVIS V2 能力成长提案", body)

    def plan(self, goal: str, analysis: str, plan_text: str = "") -> Path:
        if not goal.strip():
            raise ValueError("请描述升级目标")
        if not analysis.strip():
            raise ValueError("项目分析报告不能为空")
        if not plan_text.strip():
            plan_text = "## 初步升级计划（规则模板，尚未经过模型研判）\n1. 阅读相关模块并确认接口和依赖。\n2. 选择最小可交付切片，明确输入、输出和失败处理。\n3. 实现并补充针对性测试。\n4. 运行测试；若耗时异常，定位卡住的测试，不得判定通过。\n5. 汇总变更、测试结果和风险，等待主人审阅。"
        body = (f"## 目标\n{goal.strip()}\n\n## 项目现状（静态扫描）\n以下报告仅供规划参考，不代表测试或运行验证：\n\n```text\n{analysis.strip()}\n```\n\n## 任务计划\n{plan_text.strip()}\n\n## 验收标准\n- 目标能力可通过明确的用户入口使用。\n- 相关测试覆盖主要行为和关键失败路径。\n- Windows 安装与启动方式保持可用。\n- 如实报告测试结果。\n\n## 边界与风险\n- 本文件仅供审阅，不会自动修改代码、执行命令或部署。\n- 实施前核对涉及文件、接口和依赖；高风险或外部操作另行确认。")
        return self._save("JARVIS V2 升级计划", body)
