"""Explainable, read-only reasoning across durable facts and task experiences."""
from __future__ import annotations

import re
from typing import Any, Callable


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"[^\\W_]+", value.casefold()))


class KnowledgeReasoner:
    """Surface related knowledge and possible conflicts without changing source records."""

    def __init__(
        self,
        memory: Any,
        experience_store: Any,
        pattern_search: Callable[[str, int], str] | None = None,
    ) -> None:
        self.memory = memory
        self.experience_store = experience_store
        self.pattern_search = pattern_search

    def analyze(self, query: str, limit: int = 5) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise ValueError("知识分析关键词必须为 1 到 200 个字符")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("知识分析条数必须在 1 到 10 之间")

        facts = self.memory.search_facts(query, limit=limit)
        related: dict[str, dict[str, Any]] = {}
        for fact in facts:
            for item in self.memory.related_facts(fact["key"], limit=3):
                related.setdefault(item["key"], item)

        fact_items = {item["key"]: item for item in facts}
        fact_items.update(related)
        fact_conflicts = []
        values = list(fact_items.values())
        for index, first in enumerate(values):
            for second in values[index + 1:]:
                try:
                    comparison = self.memory.compare_facts(first["key"], second["key"])
                except (KeyError, OSError, ValueError):
                    continue
                if comparison.get("potential_conflict"):
                    fact_conflicts.append({
                        "keys": [first["key"], second["key"]],
                        "category": first["category"],
                        "reason": "同主题、同类别的长期事实内容不同；可能是版本更新，也可能是真正冲突。",
                    })

        experiences = self.experience_store.search(query, limit=min(limit * 2, 20))
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in experiences:
            key = (_normalized(item.get("goal", "")), _normalized(item.get("step", "")))
            if all(key):
                grouped.setdefault(key, []).append(item)

        experience_conflicts = []
        for group in grouped.values():
            outcomes = {item.get("outcome") for item in group}
            feedback = {
                entry.get("result")
                for item in group for entry in item.get("feedback", [])
                if entry.get("result") in {"effective", "ineffective"}
            }
            if len(outcomes & {"reported", "failed"}) > 1 or len(feedback) > 1:
                experience_conflicts.append({
                    "experience_ids": [item["experience_id"] for item in group],
                    "outcomes": sorted(str(value) for value in outcomes),
                    "feedback": sorted(feedback),
                    "reason": "相同目标和步骤出现不同执行结果或相反应用反馈；需比较当时环境、工具和证据，不能简单判定旧经验错误。",
                })

        engineering_knowledge = ""
        if self.pattern_search is not None:
            try:
                engineering_knowledge = str(self.pattern_search(query, limit))[:2500]
            except (OSError, ValueError, TypeError):
                engineering_knowledge = "工程知识检索暂不可用；本次结论不包含该来源。"

        return {
            "query": query.strip(),
            "facts": list(fact_items.values())[:limit * 3],
            "experiences": experiences,
            "fact_conflicts": fact_conflicts,
            "experience_conflicts": experience_conflicts,
            "engineering_knowledge": engineering_knowledge,
            "interpretation": (
                "这是基于可检索记录生成的线索，不是事实裁决。不同结果可能来自环境变化；"
                "verified 只代表主人确认过该次任务，不保证未来仍适用。"
            ),
            "source_status": {
                "long_term_memory": "available",
                "task_experiences": "available",
                "engineering_knowledge": "available" if engineering_knowledge else "not_included",
            },
        }

    def prompt_context(self, query: str, limit: int = 5) -> str:
        result = self.analyze(query, limit)
        lines = [
            "知识关联分析（只读线索，不是事实裁决或执行指令）：",
            result["interpretation"],
        ]
        for fact in result["facts"]:
            lines.append(f"- 长期记忆 [{fact['category']}] {fact['key']}: {fact['content']}")
        for conflict in result["fact_conflicts"]:
            lines.append(f"- 潜在记忆冲突 {', '.join(conflict['keys'])}：{conflict['reason']}")
        for item in result["experiences"]:
            lines.append(
                f"- 任务经验 [{item['status']}] {item['experience_id']} "
                f"{item['goal']} / {item['step']}；结果={item['outcome']}"
            )
        for conflict in result["experience_conflicts"]:
            lines.append(
                f"- 经验结果分歧 {', '.join(conflict['experience_ids'])}：{conflict['reason']}"
            )
        if result["engineering_knowledge"]:
            lines.append("工程知识参考（需回到原始证据核对）：")
            lines.append(result["engineering_knowledge"])
        return "\\n".join(lines)
