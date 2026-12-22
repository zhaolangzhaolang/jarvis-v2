"""Explainable, read-only reasoning across durable facts and task experiences."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _age_label(timestamp: str) -> str:
    """Describe record age without treating age as proof of truth or falsehood."""
    if not timestamp:
        return "unknown"
    try:
        value = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        age_days = max(0, (datetime.now(timezone.utc) - value).days)
    except (TypeError, ValueError):
        return "unknown"
    return "aged_over_180_days" if age_days > 180 else "recent_or_within_180_days"


class KnowledgeReasoner:
    """Surface provenance, chronology, and possible conflicts without source mutation."""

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
        fact_evidence = []
        for item in fact_items.values():
            updated_at = item.get("updated_at", "")
            freshness_at = item.get("reviewed_at") or updated_at
            fact_evidence.append({
                **item,
                "source_type": "owner_long_term_memory",
                "evidence_class": "stored_fact_not_independently_verified",
                "freshness": (
                    "needs_owner_update" if item.get("review_status") == "needs_update"
                    else _age_label(freshness_at)
                ),
                "freshness_reference_at": freshness_at,
                "source_timestamp": updated_at,
                "confidence_basis": "主人保存的结构化长期记忆；记录存在不等于当前仍然正确，需结合更新时间和当前上下文复核。",
            })
        fact_evidence.sort(key=lambda item: item.get("updated_at", ""), reverse=True)

        fact_conflicts = []
        fact_conflict_decisions = []
        values = list(fact_items.values())
        for index, first in enumerate(values):
            for second in values[index + 1:]:
                try:
                    comparison = self.memory.compare_facts(first["key"], second["key"])
                except (KeyError, OSError, ValueError):
                    continue
                if comparison.get("potential_conflict"):
                    conflict = {
                        "keys": [first["key"], second["key"]],
                        "category": first["category"],
                        "evidence": [
                            {"key": item["key"], "updated_at": item.get("updated_at", ""),
                             "content": item.get("content", "")}
                            for item in (first, second)
                        ],
                        "chronology": "按各条记忆更新时间比较；较新记录不自动证明其内容正确。",
                        "reason": "同主题、同类别的长期事实内容不同；可能是版本更新，也可能是真正冲突。",
                    }
                    try:
                        owner_decision = self.memory.fact_conflict_decision(
                            first["key"], second["key"]
                        )
                    except (KeyError, OSError, ValueError):
                        owner_decision = None
                    if owner_decision is not None:
                        fact_conflict_decisions.append({
                            **conflict,
                            "owner_decision": owner_decision,
                            "resolution": (
                                "主人已审阅并保留当前事实组合"
                                if owner_decision["status"] == "keep"
                                else "主人已审阅并标记为已修正"
                                if owner_decision["status"] == "corrected"
                                else "主人已审阅并忽略该候选"
                            ),
                        })
                    else:
                        fact_conflicts.append(conflict)

        searched_experiences = self.experience_store.search(query, limit=min(limit * 2, 20))
        revoked_experiences_excluded = sum(
            1 for item in searched_experiences if item.get("status") == "revoked"
        )
        # Revoked records remain available in the owner's journal, but never
        # enter reasoning, conflict detection, or model-facing evidence.
        experiences = [item for item in searched_experiences if item.get("status") != "revoked"]
        for item in experiences:
            item["source_type"] = "task_execution_experience"
            item["evidence_class"] = (
                "owner_confirmed_historical_outcome" if item.get("status") == "verified"
                else "historical_outcome_stale" if item.get("status") == "stale"
                else "historical_outcome_unverified"
            )
            item["freshness"] = (
                "stale" if item.get("status") == "stale"
                else _age_label(item.get("created_at") or item.get("timestamp", ""))
            )
            item["confidence_basis"] = (
                "主人曾确认当次任务的reported结果；该确认只证明当次记录，不保证当前环境或未来执行仍适用。"
                if item.get("status") == "verified"
                else "该经验已过时或数据结构版本不匹配；仅作历史背景，不得作为当前方案依据。"
                if item.get("status") == "stale"
                else "未获得主人对该次结果的确认；只能作为待核对的历史线索。"
            )
        experiences.sort(key=lambda item: item.get("created_at") or item.get("timestamp", ""), reverse=True)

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
                    "evidence": [
                        {"experience_id": item["experience_id"], "status": item.get("status"),
                         "outcome": item.get("outcome"), "created_at": item.get("created_at", ""),
                         "timestamp": item.get("timestamp", ""),
                         "source_attempt_id": item.get("source_attempt_id"),
                         "tool_names": [event.get("tool") for event in item.get("tool_events", [])],
                         "feedback": item.get("feedback", [])}
                        for item in group
                    ],
                    "chronology": "按经验创建时间排序；不同状态和时间的记录不可直接视为同等证据。",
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
            "facts": fact_evidence[:limit * 3],
            "experiences": experiences,
            "revoked_experiences_excluded": revoked_experiences_excluded,
            "fact_conflicts": fact_conflicts,
            "fact_conflict_decisions": fact_conflict_decisions,
            "experience_conflicts": experience_conflicts,
            "engineering_knowledge": engineering_knowledge,
            "interpretation": (
                "这是基于可检索记录生成的线索，不是事实裁决。长期记忆是主人保存的记录，"
                "不等于独立验证的当前事实；verified 只代表主人确认过该次任务，不保证未来仍适用。"
                "过时、未确认和工程模式记录均不得自动升级为当前事实；主人撤销的经验已从本次推理和冲突分析中排除。"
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
            lines.append(
                f"- 主人长期记忆 [{fact['category']}] [{fact['freshness']}] "
                f"{fact['key']}（更新时间={fact.get('updated_at', 'unknown')}，主人复核={fact.get('reviewed_at') or '尚未复核'}，新鲜度={fact.get('freshness', 'unknown')}）：{fact['content']}"
            )
        for conflict in result["fact_conflicts"]:
            lines.append(f"- 潜在记忆冲突 {', '.join(conflict['keys'])}：{conflict['reason']}")
        for conflict in result.get("fact_conflict_decisions", []):
            decision = conflict["owner_decision"]
            lines.append(
                f"- 主人已裁决记忆候选 {', '.join(conflict['keys'])} "
                f"[{decision['status']}]（{decision['reviewed_at']}）："
                f"{conflict['resolution']}。裁决备注={decision.get('note') or '无'}；"
                "这是针对当前内容快照的主人决定，不得重复作为未处理冲突提出。"
            )
        for item in result["experiences"]:
            lines.append(
                f"- 历史任务经验 [{item['status']}/{item['freshness']}] "
                f"{item['experience_id']} {item['goal']} / {item['step']}；"
                f"结果={item['outcome']}；创建={item.get('created_at', 'unknown')}；"
                f"核验={item['verification_status']}"
            )
        for conflict in result["experience_conflicts"]:
            lines.append(
                f"- 经验结果分歧 {', '.join(conflict['experience_ids'])}：{conflict['reason']}"
            )
        if result["engineering_knowledge"]:
            lines.append("工程知识参考（来源于历史修复记录，验证状态需回到原始证据核对）：")
            lines.append(result["engineering_knowledge"])
        return "\n".join(lines)
