"""Turn detected capability gaps into owner-reviewable growth proposals."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .repair_log import find_repair_patterns


class CapabilityGrowthEngine:
    """Create proposals from observed gaps; never install or activate capabilities."""

    def __init__(
        self,
        evolution: Any,
        experience_lookup: Callable[[str, int], str] | None = None,
        capability_registry: Any | None = None,
    ) -> None:
        self.evolution = evolution
        self.experience_lookup = experience_lookup or find_repair_patterns
        self.capability_registry = capability_registry

    @staticmethod
    def _capability_identity(gap: str) -> tuple[str, str]:
        known = {
            "browser": ("browser", "浏览器能力"),
            "email": ("email", "电子邮件能力"),
            "calendar": ("calendar", "日历与日程能力"),
            "mobile": ("mobile", "手机端能力"),
        }
        normalized = gap.strip().casefold()
        if normalized in known:
            return known[normalized]
        slug = "".join(char if char.isalnum() or char in "-_" else "-" for char in normalized).strip("-_")
        return ("gap-" + (slug[:60] or "unknown"), "待补充能力：" + gap[:100])

    def propose_for_gap(
        self,
        task_goal: str,
        capability_plan: dict | None,
        execution_review: dict,
    ) -> dict | None:
        if execution_review.get("decision") != "capability_gap":
            return None
        gaps = (capability_plan or {}).get("capability_gaps", [])
        gaps = [item for item in gaps if isinstance(item, str) and item.strip()]
        if not gaps:
            return None

        # Reuse an existing owner-reviewable proposal for the same still-planned gaps.
        # This prevents repeated task runs from creating duplicate growth proposals.
        if self.capability_registry is not None:
            existing_items = []
            for gap in dict.fromkeys(gaps):
                capability_id, _ = self._capability_identity(gap)
                try:
                    existing_items.append(self.capability_registry.get(capability_id))
                except (ValueError, OSError, RuntimeError):
                    existing_items = []
                    break
            proposal_ids = {
                item.get("proposal_id") for item in existing_items
                if item.get("status") == "planned" and isinstance(item.get("proposal_id"), str)
                and item.get("proposal_id").strip()
            }
            if (len(existing_items) == len(set(gaps)) and len(proposal_ids) == 1
                    and all(item.get("status") == "planned" for item in existing_items)):
                existing_id = next(iter(proposal_ids))
                proposal_root = getattr(self.evolution, "proposals", None)
                if proposal_root is not None and Path(existing_id).name == existing_id:
                    existing_path = Path(proposal_root) / f"{existing_id}.md"
                    if existing_path.is_file():
                        return {
                            "status": "proposal_reused",
                            "path": str(existing_path),
                            "proposal_id": existing_id,
                            "capability_gaps": list(dict.fromkeys(gaps)),
                            "linked_capabilities": [{
                                "capability_id": item["capability_id"],
                                "status": item["status"],
                                "proposal_id": item.get("proposal_id"),
                            } for item in existing_items],
                            "link_errors": [],
                            "deployment_authorized": False,
                            "installation_performed": False,
                        }

        query = " ".join([task_goal, *gaps])
        try:
            experience = self.experience_lookup(query, 3)
        except (OSError, ValueError):
            experience = "相关历史经验暂不可用；实施前需要重新调查。"
        if not isinstance(experience, str):
            experience = "相关历史经验暂不可用；实施前需要重新调查。"
        goal = "补充 JARVIS 能力：" + "、".join(dict.fromkeys(gaps))
        path = self.evolution.propose(goal, context=(
            f"## 触发任务\n{task_goal[:1000]}\n\n"
            f"## 缺失能力\n" + "\n".join(f"- {item}" for item in dict.fromkeys(gaps))
            + f"\n\n## 动态规划判断\n{str(execution_review.get('reason', ''))[:1000]}"
            + f"\n\n## 历史经验参考（必须重新核验，不代表当前方案已验证）\n{experience[:5000]}"
        ))
        proposal_path = str(Path(path))
        proposal_id = Path(path).stem
        linked_capabilities = []
        link_errors = []
        if self.capability_registry is not None:
            for gap in dict.fromkeys(gaps):
                capability_id, name = self._capability_identity(gap)
                try:
                    item = self.capability_registry.link_proposal(capability_id, name, proposal_id)
                    linked_capabilities.append({
                        "capability_id": item["capability_id"],
                        "status": item["status"],
                        "proposal_id": item.get("proposal_id"),
                    })
                except (OSError, RuntimeError, TypeError, ValueError) as exc:
                    link_errors.append({"capability_id": capability_id, "error_type": type(exc).__name__})
        return {
            "status": "proposal_created",
            "path": proposal_path,
            "proposal_id": proposal_id,
            "capability_gaps": list(dict.fromkeys(gaps)),
            "linked_capabilities": linked_capabilities,
            "link_errors": link_errors,
            "deployment_authorized": False,
            "installation_performed": False,
        }
