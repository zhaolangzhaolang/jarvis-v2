"""Persistent, local task plans with resumable step status."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import uuid
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .execution_verifier import verify_execution_evidence


STATUSES = {"pending", "in_progress", "completed", "blocked"}


_ATTEMPT_START_LOCK = threading.Lock()


def _serialize_attempt_start(method):
    """Prevent concurrent attempt starts from racing within one JARVIS process."""
    @wraps(method)
    def wrapped(*args, **kwargs):
        with _ATTEMPT_START_LOCK:
            return method(*args, **kwargs)
    return wrapped


def _safe_evidence_url(value: object) -> str | None:
    """Keep only credential-free HTTP(S) provenance without query or fragment."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    if any(ord(char) < 32 or char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.port is not None and not 1 <= parsed.port <= 65535
        ):
            return None
    except ValueError:
        return None
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, "", ""))[:2048]


class TaskStore:
    """Store lightweight task plans in the user's JARVIS_HOME directory."""

    def __init__(self, home: str | Path | None = None) -> None:
        configured_home = home if home is not None else os.getenv("JARVIS_HOME")
        root = Path(configured_home or Path.home() / ".jarvis-v2").expanduser()
        self.path = root / "tasks.json"
        # Read legacy default data when the new location is absent. The old
        # file is left untouched; the next normal write persists its contents
        # to the new location through the existing atomic-write path.
        self.legacy_path = (
            Path.home() / ".jarvis" / "tasks.json"
            if home is None and not os.getenv("JARVIS_HOME")
            else None
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _read(self) -> list[dict]:
        source = self.path
        if not source.exists() and self.legacy_path is not None:
            source = self.legacy_path
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法读取任务存储：{exc}") from exc
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise RuntimeError("任务存储格式无效；未覆盖原文件")
        return data

    def _write(self, tasks: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="tasks-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(tasks, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def create(
        self, goal: str, steps: list[str], context: dict | None = None,
        priority: str = "normal", step_dependencies: dict[int, list[int]] | None = None,
        step_evidence_requirements: dict[int, list[str]] | None = None,
        step_execution_policies: dict[int, str] | None = None,
    ) -> dict:
        goal = goal.strip() if isinstance(goal, str) else ""
        if context is not None:
            if not isinstance(context, dict):
                raise ValueError("任务上下文必须是对象")
            try:
                serialized_context = json.dumps(context, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError("任务上下文必须是可序列化的有限 JSON 数据") from exc
            if len(serialized_context) > 16000:
                raise ValueError("任务上下文超过 16000 字符限制；请拆分提案内容")
        if not isinstance(priority, str) or priority not in {"urgent", "high", "normal", "low"}:
            raise ValueError("任务优先级仅允许 urgent、high、normal、low")
        if not goal:
            raise ValueError("任务目标不能为空")
        if not isinstance(steps, list) or not steps or any(
            not isinstance(step, str) or not step.strip() for step in steps
        ):
            raise ValueError("任务步骤必须是非空字符串列表")
        if len(steps) > 50:
            raise ValueError("单个任务最多包含 50 个步骤")
        dependencies = {} if step_dependencies is None else step_dependencies
        if not isinstance(dependencies, dict):
            raise ValueError("步骤依赖必须是步骤编号到依赖编号列表的对象")
        normalized_dependencies = {}
        for step_index, required in dependencies.items():
            if isinstance(step_index, bool) or not isinstance(step_index, int) or not 1 <= step_index <= len(steps):
                raise ValueError("步骤依赖中的步骤编号无效")
            if not isinstance(required, list) or any(
                isinstance(value, bool) or not isinstance(value, int)
                or not 1 <= value <= len(steps) or value == step_index
                for value in required
            ) or len(set(required)) != len(required):
                raise ValueError("依赖编号必须是有效、去重且非自身的步骤编号列表")
            normalized_dependencies[step_index] = sorted(required)
        visiting, visited = set(), set()
        def visit(index: int) -> None:
            if index in visiting:
                raise ValueError("步骤依赖不能形成循环")
            if index in visited:
                return
            visiting.add(index)
            for dependency in normalized_dependencies.get(index, []):
                visit(dependency)
            visiting.remove(index)
            visited.add(index)
        for index in range(1, len(steps) + 1):
            visit(index)
        evidence_requirements = {} if step_evidence_requirements is None else step_evidence_requirements
        allowed_evidence = {"test_report", "file_write", "file_inspection", "webpage_read", "file_batch", "file_content", "document_delivery"}
        if not isinstance(evidence_requirements, dict):
            raise ValueError("步骤证据要求必须是步骤编号到证据类型列表的对象")
        normalized_evidence_requirements = {}
        for step_index, required in evidence_requirements.items():
            if isinstance(step_index, bool) or not isinstance(step_index, int) or not 1 <= step_index <= len(steps):
                raise ValueError("步骤证据要求中的步骤编号无效")
            if (
                not isinstance(required, list) or not required
                or any(not isinstance(item, str) or item not in allowed_evidence for item in required)
                or len(set(required)) != len(required)
            ):
                raise ValueError("步骤证据要求必须是去重后的 test_report、file_write、file_inspection、webpage_read、file_batch、file_content、document_delivery 非空列表")
            normalized_evidence_requirements[step_index] = list(required)
        execution_policies = {} if step_execution_policies is None else step_execution_policies
        if not isinstance(execution_policies, dict):
            raise ValueError("步骤执行策略必须是步骤编号到策略名称的对象")
        normalized_execution_policies = {}
        for step_index, policy in execution_policies.items():
            if (
                isinstance(step_index, bool) or not isinstance(step_index, int)
                or not 1 <= step_index <= len(steps)
                or not isinstance(policy, str)
                or policy not in {"read_only_evidence", "owner_approved_repair_proposal"}
            ):
                raise ValueError("步骤执行策略仅允许有效步骤使用 read_only_evidence 或 owner_approved_repair_proposal")
            normalized_execution_policies[step_index] = policy
        tasks = self._read()
        task = {
            "id": uuid.uuid4().hex[:12],
            "goal": goal,
            "priority": priority,
            **({"context": context} if context is not None else {}),
            "status": "pending",
            "created_at": self._now(),
            "updated_at": self._now(),
            "steps": [
                {
                    "index": index, "description": step.strip(), "status": "pending",
                    "depends_on": normalized_dependencies.get(index, []),
                    **({"required_evidence": normalized_evidence_requirements[index]}
                       if index in normalized_evidence_requirements else {}),
                    **({"execution_policy": normalized_execution_policies[index]}
                       if index in normalized_execution_policies else {}),
                    "status_history": [{"type": "status", "from": None, "to": "pending", "at": self._now()}],
                }
                for index, step in enumerate(steps, 1)
            ],
        }
        tasks.append(task)
        self._write(tasks)
        return task

    def revise_pending_task(
        self, task_id: str, goal: str, steps: list[str],
        priority: str = "normal", step_dependencies: dict[int, list[int]] | None = None,
    ) -> dict:
        """Revise an untouched pending plan while preserving an auditable prior revision."""
        goal = goal.strip() if isinstance(goal, str) else ""
        if not goal:
            raise ValueError("任务目标不能为空")
        if not isinstance(priority, str) or priority not in {"urgent", "high", "normal", "low"}:
            raise ValueError("任务优先级仅允许 urgent、high、normal、low")
        if not isinstance(steps, list) or not steps or any(
            not isinstance(step, str) or not step.strip() for step in steps
        ):
            raise ValueError("任务步骤必须是非空字符串列表")
        if len(steps) > 50:
            raise ValueError("单个任务最多包含 50 个步骤")
        dependencies = {} if step_dependencies is None else step_dependencies
        if not isinstance(dependencies, dict):
            raise ValueError("步骤依赖必须是步骤编号到依赖编号列表的对象")
        normalized_dependencies = {}
        for step_index, required in dependencies.items():
            if isinstance(step_index, bool) or not isinstance(step_index, int) or not 1 <= step_index <= len(steps):
                raise ValueError("步骤依赖中的步骤编号无效")
            if not isinstance(required, list) or any(
                isinstance(value, bool) or not isinstance(value, int)
                or not 1 <= value <= len(steps) or value == step_index
                for value in required
            ) or len(set(required)) != len(required):
                raise ValueError("依赖编号必须是有效、去重且非自身的步骤编号列表")
            normalized_dependencies[step_index] = sorted(required)
        visiting, visited = set(), set()
        def visit(index: int) -> None:
            if index in visiting:
                raise ValueError("步骤依赖不能形成循环")
            if index in visited:
                return
            visiting.add(index)
            for dependency in normalized_dependencies.get(index, []):
                visit(dependency)
            visiting.remove(index)
            visited.add(index)
        for index in range(1, len(steps) + 1):
            visit(index)

        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if task.get("status") != "pending" or any(
                step.get("status") != "pending" or step.get("execution_attempts")
                for step in task.get("steps", [])
            ):
                raise ValueError("仅允许修改尚未开始且没有执行尝试的 pending 计划")
            changed_at = self._now()
            previous = {
                "revision_id": uuid.uuid4().hex[:12],
                "at": changed_at,
                "goal": task.get("goal", ""),
                "priority": task.get("priority", "normal"),
                "steps": [
                    {"index": item.get("index"), "description": item.get("description", ""),
                     "status": item.get("status", "pending"),
                     "depends_on": list(item.get("depends_on", []))}
                    for item in task.get("steps", [])
                ],
            }
            history = (task.get("plan_revision_history", []) + [previous])[-20:]
            task["goal"] = goal
            task["priority"] = priority
            task["steps"] = [
                {"index": index, "description": description.strip(), "status": "pending",
                 "depends_on": normalized_dependencies.get(index, []),
                 "status_history": [{"type": "status", "from": None, "to": "pending", "at": changed_at}]}
                for index, description in enumerate(steps, 1)
            ]
            task["plan_revision_history"] = history
            task["updated_at"] = changed_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    @staticmethod
    def _plan_revision_snapshot(task: dict, revision_id: str | None = None) -> dict:
        return {
            "revision_id": revision_id or uuid.uuid4().hex[:12],
            "at": TaskStore._now(),
            "goal": task.get("goal", ""),
            "priority": task.get("priority", "normal"),
            "steps": [
                {"index": item.get("index"), "description": item.get("description", ""),
                 "status": item.get("status", "pending"),
                 "depends_on": list(item.get("depends_on", []))}
                for item in task.get("steps", [])
            ],
        }

    def compare_plan_revision(self, task_id: str, revision_id: str) -> dict:
        """Return a read-only comparison between the current plan and one archived revision."""
        task = self.get(task_id)
        revision = next(
            (item for item in task.get("plan_revision_history", [])
             if item.get("revision_id") == revision_id),
            None,
        )
        if revision is None:
            raise ValueError("没有找到该计划历史版本")
        current = self._plan_revision_snapshot(task)
        previous_steps = revision.get("steps", [])
        current_steps = current["steps"]
        differences = []
        for field in ("goal", "priority"):
            if revision.get(field) != current.get(field):
                differences.append({
                    "field": field, "previous": revision.get(field),
                    "current": current.get(field),
                })
        max_steps = max(len(previous_steps), len(current_steps))
        for offset in range(max_steps):
            before = previous_steps[offset] if offset < len(previous_steps) else None
            after = current_steps[offset] if offset < len(current_steps) else None
            if before != after:
                differences.append({
                    "field": "step", "index": offset + 1,
                    "previous": before, "current": after,
                })
        return {
            "task_id": task_id, "revision_id": revision_id,
            "previous": revision, "current": current,
            "differences": differences, "identical": not differences,
        }

    def restore_plan_revision(self, task_id: str, revision_id: str) -> dict:
        """Restore an archived plan only while the current plan remains untouched and pending."""
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if task.get("status") != "pending" or not task.get("steps") or any(
                step.get("status", "pending") != "pending" or step.get("execution_attempts")
                for step in task.get("steps", [])
            ):
                raise ValueError("仅允许恢复尚未开始且没有执行尝试的 pending 计划")
            history = task.get("plan_revision_history", [])
            target = next(
                (item for item in history if item.get("revision_id") == revision_id),
                None,
            )
            if target is None:
                raise ValueError("没有找到该计划历史版本")
            restored = {
                "goal": target.get("goal", ""),
                "priority": target.get("priority", "normal"),
                "steps": target.get("steps", []),
            }
            if (
                not isinstance(restored["goal"], str) or not restored["goal"].strip()
                or restored["priority"] not in {"urgent", "high", "normal", "low"}
                or not isinstance(restored["steps"], list) or not restored["steps"]
                or len(restored["steps"]) > 50
            ):
                raise ValueError("历史版本数据无效，拒绝恢复")
            current_revision = self._plan_revision_snapshot(task)
            changed_at = self._now()
            current_revision["at"] = changed_at
            task["plan_revision_history"] = (history + [current_revision])[-20:]
            task["goal"] = restored["goal"]
            task["priority"] = restored["priority"]
            task["steps"] = [
                {"index": index, "description": item["description"], "status": "pending",
                 "depends_on": list(item.get("depends_on", [])),
                 "status_history": [{"type": "status", "from": None, "to": "pending", "at": changed_at}]}
                for index, item in enumerate(restored["steps"], 1)
            ]
            task["updated_at"] = changed_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def set_step_requirements(
        self, task_id: str, step_index: int, required_evidence: list[str],
    ) -> dict:
        allowed = {"test_report", "file_write", "file_inspection", "webpage_read", "file_batch", "file_content", "document_delivery"}
        if (
            not isinstance(required_evidence, list)
            or not required_evidence
            or any(
                not isinstance(item, str) or item not in allowed
                for item in required_evidence
            )
            or len(set(required_evidence)) != len(required_evidence)
        ):
            raise ValueError("证据要求只能是去重后的 test_report、file_write、file_inspection、webpage_read、file_batch、file_content、document_delivery 非空列表")
        tasks = self._read()
        task = next((item for item in tasks if item["id"] == task_id), None)
        if task is None:
            raise ValueError("没有找到该任务")
        step = next((item for item in task["steps"] if item["index"] == step_index), None)
        if step is None:
            raise ValueError("步骤编号不存在")
        if step.get("status") == "completed":
            raise ValueError("已完成步骤不能修改证据要求；请先将步骤重新打开为 pending")
        if any(
            item.get("status") == "running"
            for item in step.get("execution_attempts", [])
        ):
            raise ValueError("步骤正在执行，不能修改证据要求；请等待本次尝试结束")
        step["required_evidence"] = list(required_evidence)
        step.setdefault("status_history", []).append({
            "type": "verification_requirements_updated",
            "required_evidence": list(required_evidence),
            "at": self._now(),
        })
        step["status_history"] = step["status_history"][-100:]
        task["updated_at"] = self._now()
        self._write(tasks)
        return task

    def approve_plan(self, task_id: str, review_note: str) -> dict:
        """Record explicit owner review and make an untouched plan eligible for scheduling."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 不能为空")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if task.get("plan_approval", {}).get("status") == "approved":
                raise ValueError("该计划已经由主人批准")
            if not isinstance(review_note, str) or not 10 <= len(review_note.strip()) <= 1000:
                raise ValueError("计划审阅说明必须为 10 到 1000 个字符")
            steps = task.get("steps", [])
            if not isinstance(steps, list) or not steps:
                raise ValueError("计划步骤无效，不能进行主人审阅")
            if any(
                not isinstance(step, dict)
                or step.get("status") != "pending"
                or step.get("execution_attempts")
                for step in steps
            ):
                raise ValueError("计划已有步骤状态变化或执行尝试，不能作为未开始计划批准")
            if task.get("status") != "pending":
                raise ValueError("只有尚未开始的 pending 计划可以进行主人审阅")
            approved_at = self._now()
            approval = {
                "status": "approved",
                "approved_at": approved_at,
                "review_note": review_note.strip()[:1000],
            }
            task["plan_approval"] = approval
            task["status"] = "in_progress"
            task["updated_at"] = approved_at
            history = task.setdefault("status_history", [])
            history.append({
                "type": "owner_plan_approved",
                "at": approved_at,
                "review_note": review_note.strip()[:1000],
            })
            task["status_history"] = history[-100:]
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def save_plan_proposal(self, task_id: str, proposal: dict) -> dict:
        """Persist a model-authored plan revision proposal without changing the active plan."""
        if not isinstance(proposal, dict):
            raise ValueError("计划调整提案必须是对象")
        decision = proposal.get("decision")
        rationale = proposal.get("rationale")
        steps = proposal.get("proposed_steps", [])
        evidence_steps = proposal.get("evidence_steps", [])
        if decision not in {"continue", "gather_evidence", "revise_plan", "ask_owner", "complete"}:
            raise ValueError("计划调整提案的 decision 无效")
        if not isinstance(rationale, str) or not 10 <= len(rationale.strip()) <= 1000:
            raise ValueError("计划调整理由必须为 10 到 1000 个字符")
        if not isinstance(steps, list) or len(steps) > 10:
            raise ValueError("新增步骤最多 10 个")
        if not isinstance(evidence_steps, list) or len(evidence_steps) > 10:
            raise ValueError("证据收集步骤最多 10 个")
        if decision == "revise_plan" and (not steps or evidence_steps):
            raise ValueError("revise_plan 必须只包含新增计划步骤")
        if decision != "revise_plan" and steps:
            raise ValueError("只有 revise_plan 可以包含计划步骤")
        if decision != "gather_evidence" and evidence_steps:
            raise ValueError("只有 gather_evidence 可以包含证据收集步骤")
        raw_questions = proposal.get("questions", [])
        if not isinstance(raw_questions, list) or len(raw_questions) > 5 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 300
            for item in raw_questions
        ):
            raise ValueError("提案问题列表无效")
        if decision == "ask_owner" and (
            len(raw_questions) != 1 or len(raw_questions[0].strip()) < 5
        ):
            raise ValueError("ask_owner 必须提出一个清晰的问题")
        tasks = self._read()
        task = next((item for item in tasks if item.get("id") == task_id), None)
        if task is None:
            raise ValueError("没有找到该任务")
        if task.get("plan_approval", {}).get("status") != "approved":
            raise ValueError("只有主人已批准的任务计划可以生成调整提案")
        if task.get("status") not in {"in_progress", "blocked"}:
            raise ValueError("只有尚未完成的任务可以生成计划调整提案")
        existing = task.get("plan_proposals", [])
        proposal_id = uuid.uuid4().hex[:12]
        base_index = len(task.get("steps", []))
        allowed_evidence = {"test_report", "file_write", "file_inspection", "webpage_read", "file_batch", "file_content", "document_delivery"}

        def normalize_steps(raw_steps: list, label: str) -> list[dict]:
            normalized = []
            for offset, item in enumerate(raw_steps, 1):
                if not isinstance(item, dict):
                    raise ValueError(f"{label}格式必须是对象")
                description = item.get("description")
                dependencies = item.get("depends_on", [])
                evidence = item.get("required_evidence", [])
                target_paths = item.get("target_paths", [])
                new_index = base_index + offset
                if not isinstance(description, str) or not description.strip() or len(description.strip()) > 500:
                    raise ValueError(f"{label}说明必须为 1 到 500 个字符")
                if not isinstance(dependencies, list) or any(
                    isinstance(value, bool) or not isinstance(value, int)
                    or value < 1 or value >= new_index for value in dependencies
                ) or len(set(dependencies)) != len(dependencies):
                    raise ValueError(f"{label}依赖必须引用已有步骤或更早的新增步骤")
                if not isinstance(evidence, list) or any(
                    not isinstance(value, str) or value not in allowed_evidence for value in evidence
                ) or len(set(evidence)) != len(evidence):
                    raise ValueError(f"{label}的必需证据类型无效")
                if label == "证据收集步骤":
                    if not evidence or not set(evidence).issubset({"file_inspection"}):
                        raise ValueError("证据收集步骤目前仅支持本地只读文件证据类型")
                    if (
                        not isinstance(target_paths, list) or not target_paths
                        or len(target_paths) > 10
                        or any(
                            not isinstance(path, str) or not path or len(path) > 240
                            or path.startswith("/") or re.match(r"^[A-Za-z]:", path)
                            or "\\" in path
                            or any(part in {"", ".", ".."} for part in path.split("/"))
                            or any(ord(char) < 32 for char in path)
                            for path in target_paths
                        )
                        or len(set(target_paths)) != len(target_paths)
                    ):
                        raise ValueError("证据收集步骤必须提供 1 到 10 个安全的相对目标路径")
                normalized_step = {
                    "index": new_index, "description": description.strip(),
                    "depends_on": sorted(dependencies), "required_evidence": list(evidence),
                }
                if label == "证据收集步骤":
                    normalized_step["evidence_target_paths"] = list(target_paths)
                normalized.append(normalized_step)
            return normalized

        saved_steps = normalize_steps(steps, "新增步骤")
        saved_evidence_steps = normalize_steps(evidence_steps, "证据收集步骤")
        requires_review = decision == "revise_plan" or (
            decision == "gather_evidence" and bool(saved_evidence_steps)
        )
        saved = {
            "proposal_id": proposal_id, "status": "pending_review" if requires_review else "advisory",
            "decision": decision, "rationale": rationale.strip(),
            "proposed_steps": saved_steps,
            "evidence_steps": saved_evidence_steps,
            "questions": [item.strip()[:300] for item in raw_questions],
            "created_at": self._now(),
        }
        task["plan_proposals"] = (existing + [saved])[-20:]
        task["updated_at"] = self._now()
        self._write(tasks)
        return saved

    def respond_to_plan_proposal_question(
        self, task_id: str, proposal_id: str, response: str,
    ) -> dict:
        """Persist the owner's answer to one Brain question without changing the task plan."""
        if not isinstance(response, str) or not 3 <= len(response.strip()) <= 1000:
            raise ValueError("主人回答必须为 3 到 1000 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if task.get("plan_approval", {}).get("status") != "approved":
                raise ValueError("任务计划尚未由主人批准")
            if task.get("status") == "completed":
                raise ValueError("已完成任务不能再回答动态规划问题")
            proposal = next(
                (item for item in task.get("plan_proposals", [])
                 if item.get("proposal_id") == proposal_id),
                None,
            )
            if proposal is None:
                raise ValueError("没有找到该计划提案")
            if isinstance(proposal.get("owner_response"), dict):
                raise ValueError("该问题已经回答；请等待 Brain 根据答案重新判断")
            if proposal.get("decision") != "ask_owner" or proposal.get("status") != "advisory":
                raise ValueError("该提案当前不接受主人问题回答")
            questions = proposal.get("questions", [])
            if not isinstance(questions, list) or len(questions) != 1:
                raise ValueError("该提案没有一个可回答的明确问题")
            answered_at = self._now()
            proposal["owner_response"] = {
                "question": questions[0],
                "response": response.strip()[:1000],
                "responded_at": answered_at,
            }
            proposal["status"] = "owner_responded"
            task["updated_at"] = answered_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def approve_plan_proposal(self, task_id: str, proposal_id: str, review_note: str) -> dict:
        """Apply an owner-approved proposal by appending steps only; never rewrite prior steps."""
        if not isinstance(review_note, str) or not 10 <= len(review_note.strip()) <= 1000:
            raise ValueError("提案审阅说明必须为 10 到 1000 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            if task.get("plan_approval", {}).get("status") != "approved":
                raise ValueError("任务计划尚未由主人批准")
            if task.get("status") == "completed":
                raise ValueError("已完成任务不能追加计划步骤")
            proposals = task.get("plan_proposals", [])
            proposal = next((item for item in proposals if item.get("proposal_id") == proposal_id), None)
            if proposal is None:
                raise ValueError("没有找到该计划调整提案")
            if proposal.get("status") == "advisory":
                raise ValueError("该提案仅供参考，不包含可追加步骤")
            if proposal.get("status") != "pending_review":
                raise ValueError("该提案已处理，不能重复批准")
            decision = proposal.get("decision")
            steps_field = "proposed_steps" if decision == "revise_plan" else (
                "evidence_steps" if decision == "gather_evidence" else None
            )
            proposed = proposal.get(steps_field, []) if steps_field else []
            if not proposed:
                raise ValueError("该提案不包含可追加的待审阅步骤")
            current_steps = task.get("steps", [])
            if len(current_steps) + len(proposed) > 50:
                raise ValueError("追加后步骤总数不能超过 50")
            # Re-check all references against the current plan at approval time.
            expected = len(current_steps) + 1
            additions = []
            for item in proposed:
                if item.get("index") != expected:
                    raise ValueError("当前计划已变化；请重新生成提案，未应用任何步骤")
                dependencies = item.get("depends_on", [])
                description = item.get("description")
                evidence = item.get("required_evidence", [])
                target_paths = item.get("evidence_target_paths", [])
                allowed_evidence = {"test_report", "file_write", "file_inspection", "webpage_read", "file_batch", "file_content", "document_delivery"}
                if (
                    not isinstance(description, str) or not description.strip()
                    or not isinstance(dependencies, list)
                    or any(isinstance(value, bool) or not isinstance(value, int)
                           or value < 1 or value >= expected for value in dependencies)
                    or len(set(dependencies)) != len(dependencies)
                    or not isinstance(evidence, list)
                    or any(not isinstance(value, str) or value not in allowed_evidence for value in evidence)
                    or len(set(evidence)) != len(evidence)
                    or (
                        decision == "gather_evidence"
                        and (
                            not isinstance(target_paths, list) or not target_paths
                            or len(target_paths) > 10
                            or any(
                                not isinstance(path, str) or not path or len(path) > 240
                                or path.startswith("/") or re.match(r"^[A-Za-z]:", path)
                                or "\\" in path
                                or any(part in {"", ".", ".."} for part in path.split("/"))
                                or any(ord(char) < 32 for char in path)
                                for path in target_paths
                            )
                            or len(set(target_paths)) != len(target_paths)
                        )
                    )
                ):
                    raise ValueError("提案步骤或依赖已失效；未应用任何步骤")
                additions.append({
                    "index": expected, "description": description.strip(),
                    "status": "pending", "depends_on": list(dependencies),
                    **({"required_evidence": list(evidence)}
                       if evidence else {}),
                    **({"evidence_target_paths": list(target_paths)}
                       if decision == "gather_evidence" else {}),
                    **({"execution_policy": "read_only_evidence"}
                       if decision == "gather_evidence" else {}),
                    "status_history": [{
                        "type": "status", "from": None, "to": "pending", "at": self._now(),
                    }],
                })
                expected += 1
            # Existing step records are deliberately left byte-for-byte unchanged.
            applied_at = self._now()
            current_steps.extend(additions)
            proposal["status"] = "approved_applied"
            proposal["approved_at"] = applied_at
            proposal["review_note"] = review_note.strip()[:1000]
            task["updated_at"] = applied_at
            task.setdefault("plan_revision_history", []).append({
                **self._plan_revision_snapshot(task),
                "at": applied_at,
                "type": "owner_approved_evidence_append" if decision == "gather_evidence"
                    else "owner_approved_append",
                "proposal_id": proposal_id,
                "added_step_indices": [item["index"] for item in additions],
                "review_note": review_note.strip()[:1000],
            })
            task["plan_revision_history"] = task["plan_revision_history"][-20:]
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def set_priority(self, task_id: str, priority: str) -> dict:
        """Change a task's scheduling priority with an auditable history event."""
        if not isinstance(priority, str) or priority not in {"urgent", "high", "normal", "low"}:
            raise ValueError("任务优先级仅允许 urgent、high、normal、low")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            previous = task.get("priority", "normal")
            task["priority"] = priority
            changed_at = self._now()
            task["priority_history"] = (task.get("priority_history", []) + [{
                "from": previous, "to": priority, "at": changed_at,
            }])[-50:]
            task["updated_at"] = changed_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def list_tasks(self, limit: int = 20) -> list[dict]:
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("任务数量必须在 1 到 100 之间")
        return self._read()[-limit:][::-1]

    def get(self, task_id: str) -> dict:
        for task in self._read():
            if task["id"] == task_id:
                return task
        raise ValueError("没有找到该任务")

    def browser_task_context(self, task_id: str, step_index: int) -> dict:
        """Return bounded task/step state and recent browser evidence for model reasoning.

        Browser evidence is external, untrusted content. This method is read-only:
        it never changes task or step status and never authorizes an action.
        """
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        task = self.get(task_id)
        step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
        if step is None:
            raise ValueError("步骤编号不存在")
        evidence = []
        for record in step.get("browser_evidence", [])[-5:]:
            if not isinstance(record, dict):
                continue
            value = record.get("evidence", "")
            evidence.append({
                "id": record.get("id"),
                "kind": record.get("kind", "browser_post_action_review"),
                "recorded_at": record.get("recorded_at"),
                "evidence": value[:1200] if isinstance(value, str) else "",
                "truncated": bool(record.get("truncated")) or (
                    isinstance(value, str) and len(value) > 1200
                ),
                "external_untrusted": True,
            })
        current_expectation = step.get("browser_expectation")
        current_expectation_id = (
            current_expectation.get("id") if isinstance(current_expectation, dict) else None
        )
        all_browser_evidence = step.get("browser_evidence", [])
        latest_browser_evidence = (
            all_browser_evidence[-1]
            if all_browser_evidence and isinstance(all_browser_evidence[-1], dict)
            else None
        )
        latest_browser_evidence_id = (
            latest_browser_evidence.get("id") if latest_browser_evidence else None
        )
        attempts = []
        for attempt in step.get("execution_attempts", [])[-5:]:
            if isinstance(attempt, dict):
                attempts.append({
                    "id": attempt.get("id"),
                    "status": attempt.get("status"),
                    "started_at": attempt.get("started_at"),
                    "finished_at": attempt.get("finished_at"),
                })
        return {
            "task_id": task["id"],
            "goal": task.get("goal", ""),
            "task_status": task.get("status", "unknown"),
            "step": {
                "index": step_index,
                "browser_expectation": {
                    "id": step.get("browser_expectation", {}).get("id"),
                    "text": step.get("browser_expectation", {}).get("text", "")[:300],
                    "source": step.get("browser_expectation", {}).get("source"),
                    "owner_confirmed": step.get("browser_expectation", {}).get("owner_confirmed") is True,
                    "recorded_at": step.get("browser_expectation", {}).get("recorded_at"),
                } if isinstance(step.get("browser_expectation"), dict) else None,
                "description": step.get("description", ""),
                "status": step.get("status", "unknown"),
                "depends_on": list(step.get("depends_on", [])),
                "execution_attempts": attempts,
                "browser_evidence": evidence,
                "browser_verifications": [
                    {
                        "id": item.get("id"), "status": item.get("status"),
                        "expected_text": item.get("expected_text", "")[:300],
                        "expectation_id": item.get("expectation_id"),
                        "expectation_owner_confirmed": item.get("expectation_owner_confirmed") is True,
                        "evidence_id": item.get("evidence_id"),
                        "evidence_truncated": bool(item.get("evidence_truncated")),
                        "is_current": (
                            item.get("expectation_owner_confirmed") is True
                            and item.get("expectation_id") == current_expectation_id
                            and item.get("evidence_id") == latest_browser_evidence_id
                            and latest_browser_evidence_id is not None
                        ),
                        "reason": item.get("reason", "")[:300],
                        "recorded_at": item.get("recorded_at"),
                        "task_step_status_changed": False, "browser_actions_performed": False,
                        "owner_confirmation_required": True,
                    }
                    for item in step.get("browser_verifications", [])[-5:]
                    if isinstance(item, dict)
                ],
            },
            "owner_approval_required": True,
            "execution_enabled": False,
            "read_only": True,
        }

    @staticmethod
    def _unfinished_step_dependencies(task: dict, step: dict) -> list[int]:
        """Return dependency indices not yet owner-confirmed as completed."""
        by_index = {item.get("index"): item for item in task.get("steps", [])}
        unfinished = []
        for dependency in step.get("depends_on", []):
            required = by_index.get(dependency)
            if required is None or required.get("status") != "completed":
                unfinished.append(dependency)
        return unfinished

    def update_step(
        self, task_id: str, step_index: int, status: str, completion_evidence: str | None = None,
        reason: str | None = None,
    ) -> dict:
        if status not in STATUSES:
            raise ValueError("状态仅允许 pending、in_progress、completed、blocked")
        if status == "completed" and completion_evidence is None:
            raise ValueError("步骤完成必须通过 confirm_step 提供主人核验的执行证据")
        if completion_evidence is not None and (
            not isinstance(completion_evidence, str) or not completion_evidence.strip()
        ):
            raise ValueError("完成确认必须提供非空的执行证据")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ValueError("状态变更原因必须是非空字符串")
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task["steps"] if item["index"] == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            if status == "completed" and step_index == 3 and (
                (task.get("context") or {}).get("type") == "capability_investigation"
            ):
                context = task.get("context") or {}
                proposal = context.get("minimal_repair_proposal") or {}
                diagnosis = context.get("root_cause_diagnosis") or {}
                reproduction_step = next(
                    (item for item in task.get("steps", []) if item.get("index") == 2), None
                )
                attempts = (reproduction_step or {}).get("execution_attempts", [])
                latest_attempt_id = attempts[-1].get("id") if attempts else None
                proposal_binding = proposal.get("diagnosis_binding") or {}
                diagnosis_binding = diagnosis.get("evidence_binding") or {}
                if (
                    context.get("root_cause_verified") is not True
                    or diagnosis.get("status") != "owner_confirmed"
                    or proposal.get("status") != "owner_approved"
                    or not (proposal.get("owner_review") or {}).get("reviewed_at")
                    or not latest_attempt_id
                    or proposal_binding.get("reproduction_execution_attempt_id") != latest_attempt_id
                    or proposal_binding.get("original_execution_attempt_id")
                        != diagnosis_binding.get("original_execution_attempt_id")
                    or proposal_binding.get("reproduction_execution_attempt_id")
                        != diagnosis_binding.get("reproduction_execution_attempt_id")
                    or proposal_binding.get("target") != diagnosis_binding.get("target")
                    or proposal_binding.get("diagnosis_reviewed_at")
                        != (diagnosis.get("owner_review") or {}).get("reviewed_at")
                ):
                    raise ValueError("第 3 步必须先提交并由主人批准绑定当前已确认根因和最新复现证据的最小修复提案")
            if status == "completed" and step.get("required_evidence"):
                report = verify_execution_evidence(step)
                if not report["ready_for_owner_review"]:
                    details = "；".join(report["issues"]) or "未满足必需证据要求"
                    raise ValueError("步骤执行证据未通过核验，拒绝确认完成：" + details)
            if status == "completed" and any(
                item.get("status") == "running"
                for item in step.get("execution_attempts", [])
            ):
                raise ValueError("步骤仍有运行中的执行尝试，不能确认完成")
            if status in {"in_progress", "completed"}:
                unfinished = self._unfinished_step_dependencies(task, step)
                if unfinished:
                    indices = "、".join(str(index) for index in unfinished)
                    raise ValueError(f"前置步骤尚未由主人确认完成：{indices}")
            previous_status = step["status"]
            dependent_steps = []
            if previous_status == "completed" and status != "completed":
                invalidated_indices = {step_index}
                changed = True
                while changed:
                    changed = False
                    for candidate in task["steps"]:
                        candidate_index = candidate.get("index")
                        if candidate_index in invalidated_indices:
                            continue
                        if any(
                            dependency in invalidated_indices
                            for dependency in candidate.get("depends_on", [])
                        ):
                            invalidated_indices.add(candidate_index)
                            dependent_steps.append(candidate)
                            changed = True
                if any(
                    attempt.get("status") == "running"
                    for candidate in dependent_steps
                    for attempt in candidate.get("execution_attempts", [])
                ):
                    raise ValueError(
                        "存在正在执行的下游步骤，不能重新打开此前置步骤；请先结束下游执行尝试"
                    )
            changed_at = self._now()
            for candidate in dependent_steps:
                if candidate.get("status") != "completed":
                    continue
                candidate_history = candidate.setdefault("status_history", [])
                candidate.pop("completion_evidence", None)
                candidate.pop("completion_confirmed_at", None)
                candidate.pop("block_reason", None)
                candidate["status"] = "pending"
                candidate_history.append({
                    "type": "dependency_invalidated",
                    "from": "completed",
                    "to": "pending",
                    "invalidated_by_step": step_index,
                    "at": changed_at,
                    "reason": "前置步骤重新打开，原完成确认不再适用",
                })
                candidate["status_history"] = candidate_history[-100:]
            history = step.setdefault("status_history", [])
            event = {"type": "status", "from": previous_status, "to": status, "at": changed_at}
            if reason is not None:
                event["reason"] = reason.strip()[:1000]
                if status == "blocked":
                    step["block_reason"] = event["reason"]
            elif status != "blocked":
                step.pop("block_reason", None)
            if status == "completed" and completion_evidence is not None:
                step["completion_evidence"] = completion_evidence.strip()[:2000]
                step["completion_confirmed_at"] = changed_at
                event["evidence"] = step["completion_evidence"]
            elif status != "completed":
                # A reopened step must not display stale completion proof as
                # if it still applied to the current execution.
                step.pop("completion_evidence", None)
                step.pop("completion_confirmed_at", None)
            history.append(event)
            step["status_history"] = history[-100:]
            step["status"] = status
            task["updated_at"] = self._now()
            statuses = [item["status"] for item in task["steps"]]
            if all(value == "completed" for value in statuses):
                task["status"] = "completed"
            elif "blocked" in statuses:
                task["status"] = "blocked"
            elif "in_progress" in statuses or "completed" in statuses:
                task["status"] = "in_progress"
            else:
                task["status"] = "pending"
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def confirm_step(self, task_id: str, step_index: int, evidence: str) -> dict:
        """Mark a step complete while preserving owner evidence and enforcing declared proof."""
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("完成确认必须提供非空的执行证据")
        task = self.get(task_id)
        step = next((item for item in task["steps"] if item["index"] == step_index), None)
        if step is None:
            raise ValueError("步骤编号不存在")
        return self.update_step(
            task_id, step_index, "completed", completion_evidence=evidence.strip()
        )

    def record_step_result(self, task_id: str, step_index: int, result: str) -> dict:
        """Persist the latest execution report without changing the step status."""
        if not isinstance(result, str) or not result.strip():
            raise ValueError("步骤结果不能为空")
        if len(result) > 4000:
            result = result[:4000] + "\n[结果已截断]"
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task["steps"] if item["index"] == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            result_at = self._now()
            step["last_result"] = result
            step["result_updated_at"] = result_at
            history = step.setdefault("status_history", [])
            history.append({"type": "execution_report", "at": result_at})
            step["status_history"] = history[-100:]
            task["updated_at"] = self._now()
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def record_investigation_diagnosis(self, task_id: str, diagnosis: dict) -> dict:
        """Persist a structured diagnosis bound to the latest verified reproduction attempt."""
        if not isinstance(diagnosis, dict):
            raise ValueError("根因诊断必须是 JSON 对象")
        required_text = ("root_cause", "reproduction_summary", "impact")
        safe = {}
        for key in required_text:
            value = diagnosis.get(key)
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 2000:
                raise ValueError(f"根因诊断字段 {key} 必须是 1 到 2000 个字符")
            safe[key] = value.strip()
        for key in ("evidence", "uncertainties"):
            value = diagnosis.get(key)
            if (not isinstance(value, list) or len(value) > 20
                    or any(not isinstance(item, str) or not item.strip() or len(item.strip()) > 1000
                           for item in value)):
                raise ValueError(f"根因诊断字段 {key} 必须是最多 20 条非空文本")
            safe[key] = [item.strip() for item in value]
        if not safe["evidence"]:
            raise ValueError("根因诊断至少需要一条具体证据")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            context = task.get("context") or {}
            if context.get("type") != "capability_investigation":
                raise ValueError("该任务不是能力验收调查任务")
            step = next((item for item in task.get("steps", []) if item.get("index") == 2), None)
            if step is None or step.get("status") != "completed":
                raise ValueError("必须先完成并由主人确认第 2 步复现诊断")
            report = verify_execution_evidence(step)
            if not report.get("ready_for_owner_review"):
                raise ValueError("第 2 步执行证据未通过核验：" + "；".join(report.get("issues", [])))
            attempts = step.get("execution_attempts", [])
            attempt = attempts[-1] if attempts else {}
            matching_reports = [
                item for item in report.get("verified_checks", [])
                if item.get("type") == "test_report"
                and item.get("target") == context.get("target")
            ]
            if len(matching_reports) != 1:
                raise ValueError("最近一次复现报告必须与原始失败验收目标一致")
            if attempt.get("id") == context.get("execution_attempt_id"):
                raise ValueError("复现尝试必须是调查任务中新产生的尝试，不能复用原始失败尝试")
            safe["evidence_binding"] = {
                "original_execution_attempt_id": context.get("execution_attempt_id"),
                "reproduction_execution_attempt_id": attempt.get("id"),
                "target": context.get("target"),
                "test_report": matching_reports[0],
                "verified_at": self._now(),
            }
            safe["status"] = "awaiting_owner_review"
            safe["owner_review"] = None
            context["root_cause_diagnosis"] = safe
            context["root_cause_verified"] = False
            task["context"] = context
            task["updated_at"] = self._now()
            self._write(tasks)
            return task
        raise ValueError("没有找到该调查任务")

    def confirm_investigation_root_cause(self, task_id: str, review_note: str) -> dict:
        """Record owner approval as pending until the capability registry is synchronized."""
        if not isinstance(review_note, str) or not review_note.strip() or len(review_note.strip()) > 2000:
            raise ValueError("主人审阅说明必须是 1 到 2000 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            context = task.get("context") or {}
            if context.get("type") != "capability_investigation":
                raise ValueError("该任务不是能力验收调查任务")
            diagnosis = context.get("root_cause_diagnosis")
            if not isinstance(diagnosis, dict):
                raise ValueError("没有可供主人确认的结构化根因诊断")
            if diagnosis.get("status") not in {
                "awaiting_owner_review", "owner_confirmed_pending_registry_sync",
            }:
                raise ValueError("没有可供主人确认的结构化根因诊断，或该诊断已完成同步")
            # Re-check freshness on every retry; a later reproduction attempt invalidates approval.
            step = next((item for item in task.get("steps", []) if item.get("index") == 2), None)
            if step is None or step.get("status") != "completed":
                raise ValueError("复现诊断步骤尚未由主人确认完成")
            attempts = step.get("execution_attempts", [])
            latest_id = attempts[-1].get("id") if attempts else None
            binding = diagnosis.get("evidence_binding") or {}
            if (not latest_id or binding.get("reproduction_execution_attempt_id") != latest_id
                    or binding.get("original_execution_attempt_id") != context.get("execution_attempt_id")
                    or binding.get("target") != context.get("target")):
                raise ValueError("根因诊断证据已过期或与原始失败记录不匹配")
            if diagnosis.get("status") == "awaiting_owner_review":
                diagnosis["status"] = "owner_confirmed_pending_registry_sync"
                diagnosis["owner_review"] = {
                    "status": "approved",
                    "note": review_note.strip(),
                    "reviewed_at": self._now(),
                }
                diagnosis["registry_sync"] = {"status": "pending"}
                context["root_cause_diagnosis"] = diagnosis
                context["root_cause_verified"] = False
                task["context"] = context
                task["updated_at"] = self._now()
                self._write(tasks)
            else:
                # Preserve the original owner decision while allowing idempotent registry retries.
                pass
            return task
        raise ValueError("没有找到该调查任务")


    def record_minimal_repair_proposal(self, task_id: str, proposal: dict) -> dict:
        """Store a read-only repair proposal bound to the owner's verified diagnosis."""
        if not isinstance(proposal, dict):
            raise ValueError("最小修复提案必须是 JSON 对象")
        text_fields = ("scope", "rollback_plan")
        safe = {}
        for key in text_fields:
            value = proposal.get(key)
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 2000:
                raise ValueError(f"提案字段 {key} 必须是 1 到 2000 个字符")
            safe[key] = value.strip()
        for key in ("files", "expected_changes", "risks", "validation_plan"):
            values = proposal.get(key)
            limit = 20 if key != "files" else 30
            if (
                not isinstance(values, list) or not values or len(values) > limit
                or any(not isinstance(item, str) or not item.strip() or len(item.strip()) > 1000
                       for item in values)
            ):
                raise ValueError(f"提案字段 {key} 必须是 1 到 {limit} 条非空文本")
            safe[key] = [item.strip() for item in values]
        for file_path in safe["files"]:
            normalized = file_path.replace("\\", "/")
            if (
                normalized.startswith("/")
                or ":" in normalized
                or any(part in {"", ".", ".."} for part in normalized.split("/"))
            ):
                raise ValueError("提案文件路径必须是安全的仓库相对路径")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            context = task.get("context") or {}
            diagnosis = context.get("root_cause_diagnosis") or {}
            if (
                context.get("type") != "capability_investigation"
                or context.get("root_cause_verified") is not True
                or diagnosis.get("status") != "owner_confirmed"
                or (diagnosis.get("owner_review") or {}).get("status") != "approved"
            ):
                raise ValueError("未完成主人根因确认，不能创建正式最小修复提案")
            binding = diagnosis.get("evidence_binding") or {}
            if (
                not binding.get("original_execution_attempt_id")
                or not binding.get("reproduction_execution_attempt_id")
                or not binding.get("target")
                or binding.get("target") != context.get("target")
            ):
                raise ValueError("已确认根因缺少完整原始失败与复现证据绑定")
            step = next((item for item in task.get("steps", []) if item.get("index") == 3), None)
            if step is None:
                raise ValueError("调查任务缺少最小修复提案步骤")
            safe["proposal_id"] = str(uuid.uuid4())
            safe["status"] = "awaiting_owner_review"
            safe["created_at"] = self._now()
            safe["diagnosis_binding"] = {
                "original_execution_attempt_id": binding["original_execution_attempt_id"],
                "reproduction_execution_attempt_id": binding["reproduction_execution_attempt_id"],
                "target": binding["target"],
                "diagnosis_root_cause": diagnosis.get("root_cause"),
                "diagnosis_reviewed_at": (diagnosis.get("owner_review") or {}).get("reviewed_at"),
            }
            context["minimal_repair_proposal"] = safe
            task["context"] = context
            task["updated_at"] = self._now()
            self._write(tasks)
            return task
        raise ValueError("没有找到该调查任务")

    def approve_minimal_repair_proposal(self, task_id: str, review_note: str) -> dict:
        """Record explicit owner approval; this never executes or applies the proposal."""
        if not isinstance(review_note, str) or not review_note.strip() or len(review_note.strip()) > 2000:
            raise ValueError("提案审阅说明必须是 1 到 2000 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            context = task.get("context") or {}
            proposal = context.get("minimal_repair_proposal") or {}
            diagnosis = context.get("root_cause_diagnosis") or {}
            binding = proposal.get("diagnosis_binding") or {}
            current = diagnosis.get("evidence_binding") or {}
            if (
                context.get("type") != "capability_investigation"
                or context.get("root_cause_verified") is not True
                or diagnosis.get("status") != "owner_confirmed"
                or proposal.get("status") != "awaiting_owner_review"
                or binding.get("original_execution_attempt_id") != current.get("original_execution_attempt_id")
                or binding.get("reproduction_execution_attempt_id") != current.get("reproduction_execution_attempt_id")
                or binding.get("target") != current.get("target")
                or binding.get("diagnosis_reviewed_at") != (diagnosis.get("owner_review") or {}).get("reviewed_at")
            ):
                raise ValueError("提案缺失、已过期或与当前已确认根因不匹配")
            proposal["status"] = "owner_approved"
            proposal["owner_review"] = {
                "status": "approved",
                "note": review_note.strip(),
                "reviewed_at": self._now(),
            }
            context["minimal_repair_proposal"] = proposal
            task["context"] = context
            task["updated_at"] = self._now()
            self._write(tasks)
            return task
        raise ValueError("没有找到该调查任务")

    def finalize_investigation_root_cause_sync(
        self, task_id: str, registry_result: dict,
    ) -> dict:
        """Finalize only when the returned registry record proves the matching diagnosis was stored."""
        if not isinstance(registry_result, dict):
            raise ValueError("缺少能力记录同步结果，不能最终确认根因")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            context = task.get("context") or {}
            diagnosis = context.get("root_cause_diagnosis")
            if (
                context.get("type") != "capability_investigation"
                or not isinstance(diagnosis, dict)
            ):
                raise ValueError("该任务没有可同步的能力根因诊断")
            if (
                diagnosis.get("status") == "owner_confirmed"
                and (diagnosis.get("registry_sync") or {}).get("status") == "succeeded"
                and context.get("root_cause_verified") is True
            ):
                return task
            if diagnosis.get("status") != "owner_confirmed_pending_registry_sync":
                raise ValueError("根因诊断不处于待能力记录同步状态")
            review = diagnosis.get("owner_review") or {}
            if review.get("status") != "approved" or not review.get("reviewed_at"):
                raise ValueError("待同步诊断缺少有效的主人审阅记录")
            verification = registry_result.get("verification") or {}
            follow_up = verification.get("follow_up") or {}
            stored = follow_up.get("root_cause_diagnosis") or {}
            expected_binding = diagnosis.get("evidence_binding") or {}
            stored_binding = stored.get("evidence_binding") or {}
            if (
                registry_result.get("capability_id") != context.get("capability_id")
                or registry_result.get("version") != context.get("capability_version")
                or follow_up.get("status") != "investigation_required"
                or follow_up.get("investigation_task_id") != task_id
                or follow_up.get("root_cause_verified") is not True
                or stored.get("status") != "owner_confirmed"
                or (stored.get("registry_sync") or {}).get("status") != "succeeded"
                or stored_binding.get("original_execution_attempt_id")
                    != expected_binding.get("original_execution_attempt_id")
                or stored_binding.get("reproduction_execution_attempt_id")
                    != expected_binding.get("reproduction_execution_attempt_id")
                or stored_binding.get("target") != expected_binding.get("target")
                or (stored.get("owner_review") or {}).get("reviewed_at")
                    != review.get("reviewed_at")
            ):
                raise ValueError("能力记录未证明已同步当前调查任务的根因诊断")
            diagnosis["status"] = "owner_confirmed"
            diagnosis["registry_sync"] = {
                "status": "succeeded",
                "completed_at": self._now(),
            }
            context["root_cause_diagnosis"] = diagnosis
            context["root_cause_verified"] = True
            task["context"] = context
            task["updated_at"] = self._now()
            self._write(tasks)
            return task
        raise ValueError("没有找到该调查任务")

    def record_approved_repair_result(
        self, task_id: str, step_index: int, result: dict,
    ) -> dict:
        """Link a separately owner-approved repair outcome to its originating task step."""
        if not isinstance(result, dict):
            raise ValueError("修复结果必须是对象")
        required_text = ("approval_id", "path", "verification_target", "status", "verification_status")
        safe = {}
        for key in required_text:
            value = result.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"修复结果缺少有效字段：{key}")
            safe[key] = value.strip()[:240]
        digest = result.get("proposed_sha256", "")
        if digest and (not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest.lower())):
            raise ValueError("修复结果 proposed_sha256 无效")
        if digest:
            safe["proposed_sha256"] = digest.lower()
        exit_code = result.get("exit_code")
        if exit_code is not None:
            if isinstance(exit_code, bool) or not isinstance(exit_code, int):
                raise ValueError("修复结果 exit_code 必须是整数或 null")
            safe["exit_code"] = exit_code
        duration = result.get("duration_seconds")
        if duration is not None:
            if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0:
                raise ValueError("修复结果 duration_seconds 无效")
            safe["duration_seconds"] = min(float(duration), 86400.0)
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task["steps"] if item["index"] == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            records = step.setdefault("owner_approved_repairs", [])
            if any(item.get("approval_id") == safe["approval_id"] for item in records):
                raise ValueError("该审批修复结果已关联，拒绝重复记录")
            recorded_at = self._now()
            safe["recorded_at"] = recorded_at
            records.append(safe)
            step["owner_approved_repairs"] = records[-20:]
            history = step.setdefault("status_history", [])
            history.append({"type": "owner_approved_repair_linked", "approval_id": safe["approval_id"], "at": recorded_at})
            step["status_history"] = history[-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def record_approved_repair_batch_result(
        self, task_id: str, step_index: int, result: dict,
    ) -> dict:
        """Link a bounded multi-file repair outcome without completing its task step."""
        if not isinstance(result, dict):
            raise ValueError("批次修复结果必须是对象")
        required = ("approval_id", "batch_id", "status", "verification_target", "verification_status")
        safe = {}
        for key in required:
            value = result.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"批次修复结果缺少有效字段：{key}")
            safe[key] = value.strip()[:240]
        allowed_statuses = {
            "verified", "verification_failed", "verification_timeout", "verification_error",
            "preflight_failed", "write_failed", "partial_write_failure", "audit_log_failed",
        }
        if safe["status"] not in allowed_statuses:
            raise ValueError("批次修复结果状态无效")
        files = result.get("files", [])
        if not isinstance(files, list) or len(files) > 20:
            raise ValueError("批次文件摘要必须是最多20项的数组")
        safe_files = []
        seen = set()
        for item in files:
            if not isinstance(item, dict):
                raise ValueError("批次文件摘要格式无效")
            path, operation, digest, write_status = (
                item.get("path"), item.get("operation"), item.get("proposed_sha256"),
                item.get("write_status"),
            )
            if (not isinstance(path, str) or not path.strip() or path in seen
                    or operation not in {"create", "replace"}
                    or write_status not in {"written", "failed", "write_started_unconfirmed"}):
                raise ValueError("批次文件摘要字段无效")
            if not isinstance(digest, str) or len(digest) != 64 or any(
                char not in "0123456789abcdef" for char in digest.lower()
            ):
                raise ValueError("批次文件 proposed_sha256 无效")
            seen.add(path)
            safe_files.append({
                "path": path.strip()[:300], "operation": operation,
                "proposed_sha256": digest.lower(), "write_status": write_status,
            })
        failed_path = result.get("failed_path")
        if failed_path is not None and (not isinstance(failed_path, str) or len(failed_path) > 300):
            raise ValueError("批次 failed_path 无效")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            records = step.setdefault("owner_approved_repair_batches", [])
            if any(item.get("approval_id") == safe["approval_id"] for item in records):
                raise ValueError("该批次审批结果已关联，拒绝重复记录")
            safe["files"] = safe_files
            safe["failed_path"] = failed_path
            safe["file_count"] = len(safe_files)
            safe["recorded_at"] = self._now()
            records.append(safe)
            step["owner_approved_repair_batches"] = records[-20:]
            history = step.setdefault("status_history", [])
            history.append({
                "type": "owner_approved_repair_batch_linked",
                "approval_id": safe["approval_id"], "at": safe["recorded_at"],
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = safe["recorded_at"]
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def record_file_deliverable_verification(
        self, task_id: str, step_index: int, approval_id: str, verification: dict,
    ) -> dict:
        """Persist bounded current-file hash checks without completing the task step."""
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ValueError("文件交付核验必须关联有效审批编号")
        if not isinstance(verification, dict):
            raise ValueError("文件交付核验结果必须是对象")
        status = verification.get("status")
        allowed = {"matched", "mismatch", "incomplete_batch", "tests_not_passed", "no_files"}
        if status not in allowed:
            raise ValueError("文件交付核验状态无效")
        files = verification.get("files", [])
        if not isinstance(files, list) or len(files) > 20:
            raise ValueError("文件交付核验摘要必须是最多20项的数组")
        safe_files = []
        seen = set()
        for item in files:
            if not isinstance(item, dict):
                raise ValueError("文件交付核验摘要格式无效")
            path, expected, current, file_status = (
                item.get("path"), item.get("expected_sha256"),
                item.get("current_sha256"), item.get("status"),
            )
            if not isinstance(path, str) or not path.strip() or path in seen:
                raise ValueError("文件交付核验路径无效或重复")
            if not isinstance(expected, str) or len(expected) != 64 or any(
                char not in "0123456789abcdef" for char in expected.lower()
            ):
                raise ValueError("文件交付核验 expected_sha256 无效")
            if current is not None and (
                not isinstance(current, str) or len(current) != 64 or any(
                    char not in "0123456789abcdef" for char in current.lower()
                )
            ):
                raise ValueError("文件交付核验 current_sha256 无效")
            if file_status not in {"matched", "changed", "unavailable", "not_written"}:
                raise ValueError("文件交付核验文件状态无效")
            seen.add(path)
            safe_files.append({
                "path": path.strip()[:300],
                "expected_sha256": expected.lower(),
                "current_sha256": current.lower() if isinstance(current, str) else None,
                "status": file_status,
            })
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            batches = step.get("owner_approved_repair_batches", [])
            batch = next(
                (item for item in batches if isinstance(item, dict) and item.get("approval_id") == approval_id),
                None,
            )
            if batch is None:
                raise ValueError("找不到对应的主人审批批次")
            record = {
                "status": status,
                "batch_status": str(verification.get("batch_status", batch.get("status", "unknown")))[:80],
                "files": safe_files,
                "file_count": len(safe_files),
                "verified_at": self._now(),
                "read_only": True,
                "task_completion_authorized": False,
            }
            history = batch.setdefault("verification_history", [])
            history.append(record)
            batch["verification_history"] = history[-10:]
            batch["latest_verification"] = record
            status_history = step.setdefault("status_history", [])
            status_history.append({
                "type": "file_deliverables_verified",
                "approval_id": approval_id,
                "verification_status": status,
                "at": record["verified_at"],
            })
            step["status_history"] = status_history[-100:]
            task["updated_at"] = record["verified_at"]
            self._write(tasks)
            return record
        raise ValueError("没有找到该任务")

    def record_browser_evidence(
        self, task_id: str, step_index: int, evidence: str,
    ) -> dict:
        """Attach an owner-requested browser review record to a task step."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("浏览器复查证据不能为空")
        safe_evidence = evidence.strip()[:6000]
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            recorded_at = self._now()
            record = {
                "id": uuid.uuid4().hex[:12],
                "kind": "browser_post_action_review",
                "recorded_at": recorded_at,
                "evidence": safe_evidence,
                "truncated": len(evidence.strip()) > len(safe_evidence),
            }
            records = step.setdefault("browser_evidence", [])
            records.append(record)
            step["browser_evidence"] = records[-10:]
            history = step.setdefault("status_history", [])
            history.append({
                "type": "browser_evidence_recorded", "evidence_id": record["id"],
                "at": recorded_at,
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def set_browser_expectation(
        self, task_id: str, step_index: int, expected_text: str,
    ) -> dict:
        """Persist a criterion explicitly supplied and confirmed by the owner UI."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        if not isinstance(expected_text, str) or not expected_text.strip() or len(expected_text.strip()) > 300:
            raise ValueError("预期文本必须为 1 到 300 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            recorded_at = self._now()
            expectation = {
                "id": uuid.uuid4().hex[:12],
                "text": " ".join(expected_text.split()),
                "source": "owner_desktop_confirmation",
                "owner_confirmed": True,
                "recorded_at": recorded_at,
            }
            step["browser_expectation"] = expectation
            history = step.setdefault("status_history", [])
            history.append({
                "type": "browser_expectation_owner_confirmed",
                "expectation_id": expectation["id"],
                "at": recorded_at,
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return expectation
        raise ValueError("没有找到该任务")

    def set_file_content_expectation(
        self, task_id: str, step_index: int, path: str, expected_text: str,
    ) -> dict:
        """Persist an exact document-content criterion explicitly supplied by the owner."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        if not isinstance(path, str) or not path.strip() or len(path.strip()) > 300:
            raise ValueError("文件路径必须是 1 到 300 个字符")
        if not isinstance(expected_text, str) or not expected_text.strip() or len(expected_text.strip()) > 300:
            raise ValueError("预期文本必须为 1 到 300 个字符")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            if step.get("status") == "completed":
                raise ValueError("已完成步骤不能修改文件内容验收标准；请先重新打开步骤")
            if any(item.get("status") == "running" for item in step.get("execution_attempts", [])):
                raise ValueError("步骤正在执行，不能修改文件内容验收标准")
            recorded_at = self._now()
            expectation = {
                "id": uuid.uuid4().hex[:12],
                "path": path.strip().replace("\\", "/"),
                "text": " ".join(expected_text.split()),
                "source": "owner_cli_confirmation",
                "owner_confirmed": True,
                "recorded_at": recorded_at,
            }
            step["file_content_expectation"] = expectation
            step.setdefault("status_history", []).append({
                "type": "file_content_expectation_owner_confirmed",
                "expectation_id": expectation["id"],
                "at": recorded_at,
            })
            step["status_history"] = step["status_history"][-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return expectation
        raise ValueError("没有找到该任务")

    def validate_document_delivery_target(
        self, task_id: str, step_index: int, attempt_id: str,
    ) -> bool:
        """Read-only preflight that an owner approval still targets the current reported attempt."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("执行尝试 ID 必须是非空文本")
        for task in self._read():
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None or step.get("status") != "in_progress":
                raise ValueError("任务步骤已结束或离开 in_progress，不能批准旧文档提案")
            attempts = step.get("execution_attempts", [])
            if (
                step.get("last_result_attempt_id") != attempt_id
                or not attempts
                or not isinstance(attempts[-1], dict)
                or attempts[-1].get("id") != attempt_id
                or attempts[-1].get("status") != "reported"
            ):
                raise ValueError("文档提案所属执行尝试尚未报告或已过期")
            if not any(
                isinstance(event, dict)
                and event.get("tool_name") == "prepare_document_delivery"
                and event.get("status") == "success"
                for event in attempts[-1].get("tool_events", [])
            ):
                raise ValueError("原执行尝试中没有成功的文档提案工具事件")
            return True
        raise ValueError("没有找到该任务")

    def record_document_delivery_result(
        self, task_id: str, step_index: int, attempt_id: str, result: dict,
    ) -> dict:
        """Attach a separately owner-approved document write to its originating reported attempt."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("执行尝试 ID 必须是非空文本")
        if not isinstance(result, dict):
            raise ValueError("文档交付结果必须是对象")
        approval_id = result.get("approval_id")
        path = result.get("path")
        digest = result.get("proposed_sha256")
        operation = result.get("operation")
        task_context = result.get("task_context")
        if (
            result.get("status") != "delivered"
            or result.get("artifact_type") != "document"
            or result.get("approval_consumed") is not True
            or result.get("write_performed") is not True
            or result.get("tests_scheduled") is not False
            or result.get("verification_status") != "matched"
            or result.get("verified_sha256") != digest
            or not isinstance(approval_id, str) or not approval_id.strip()
            or not isinstance(path, str) or not path.strip() or len(path) > 300
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest.lower())
            or operation not in {"create", "replace"}
            or not isinstance(task_context, dict)
            or task_context.get("task_id") != task_id
            or task_context.get("step_index") != step_index
            or task_context.get("attempt_id") != attempt_id
        ):
            raise ValueError("文档交付结果缺少有效主人审批、文件哈希或任务关联信息")
        raw_path = Path(path)
        if (
            raw_path.is_absolute()
            or any(part in {"", ".", ".."} for part in raw_path.parts)
            or any(part.startswith(".") or part in {"node_modules", "dist", "build", "__pycache__"} for part in raw_path.parts)
        ):
            raise ValueError("文档交付路径必须是工作区内的规范相对路径")
        suffix = raw_path.suffix.lower()
        if suffix not in {".md", ".markdown", ".txt", ".csv", ".json"}:
            raise ValueError("文档交付路径格式无效")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            if step.get("status") != "in_progress":
                raise ValueError("只有仍处于 in_progress 的步骤才能追加文档交付证据")
            attempts = step.get("execution_attempts", [])
            attempt = next(
                (item for item in attempts if isinstance(item, dict) and item.get("id") == attempt_id),
                None,
            )
            if attempt is None or attempt.get("status") != "reported":
                raise ValueError("文档交付必须关联已正常报告的原始执行尝试")
            if step.get("last_result_attempt_id") != attempt_id:
                raise ValueError("文档交付与当前步骤报告记录不匹配")
            original_proposal_event = any(
                isinstance(event, dict)
                and event.get("tool_name") == "prepare_document_delivery"
                and event.get("status") == "success"
                for event in attempt.get("tool_events", [])
            )
            if not original_proposal_event:
                raise ValueError("原执行尝试中没有成功的文档提案工具事件")
            if not attempts or not isinstance(attempts[-1], dict) or attempts[-1].get("id") != attempt_id:
                raise ValueError("已有更新的执行尝试；拒绝把旧文档交付证据关联到新尝试")
            events = attempt.setdefault("tool_events", [])
            if any(
                isinstance(event, dict)
                and event.get("tool_name") == "approve_document_delivery"
                and isinstance(event.get("result_evidence"), dict)
                and event["result_evidence"].get("approval_id") == approval_id
                for event in events
            ):
                raise ValueError("该文档授权结果已经记录，不能重复关联")
            recorded_at = self._now()
            evidence = {
                "kind": "document_delivery",
                "result_status": "delivered",
                "path": path.replace("\\", "/"),
                "sha256": digest.lower(),
                "operation": operation,
                "approval_id": approval_id[:100],
                "artifact_format": suffix.lstrip(".")[:20],
                "write_performed": True,
                "post_write_verified": True,
            }
            event = {
                "tool_name": "approve_document_delivery",
                "status": "success",
                "result_length": 0,
                "result_evidence": evidence,
                "recorded_at": recorded_at,
            }
            events.append(event)
            attempt["tool_events"] = events[-20:]
            prior_failed = any(item.get("status") == "failed" for item in attempt["tool_events"] if isinstance(item, dict))
            successful = sum(item.get("status") == "success" for item in attempt["tool_events"] if isinstance(item, dict))
            failed = sum(item.get("status") == "failed" for item in attempt["tool_events"] if isinstance(item, dict))
            attempt["tool_call_assessment"] = {
                "call_count": len(attempt["tool_events"]),
                "successful_returns": successful,
                "failed_calls": failed,
                "later_success_after_failure": prior_failed,
            }
            record = {
                "id": uuid.uuid4().hex[:12],
                "approval_id": approval_id[:100],
                "attempt_id": attempt_id,
                "path": path.replace("\\", "/"),
                "sha256": digest.lower(),
                "operation": operation,
                "artifact_format": suffix.lstrip("."),
                "owner_approved": True,
                "write_performed": True,
                "post_write_verified": True,
                "tests_scheduled": False,
                "recorded_at": recorded_at,
            }
            deliveries = step.setdefault("document_deliveries", [])
            deliveries.append(record)
            step["document_deliveries"] = deliveries[-10:]
            history = step.setdefault("status_history", [])
            history.append({
                "type": "document_delivery_owner_approved",
                "delivery_id": record["id"],
                "attempt_id": attempt_id,
                "at": recorded_at,
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return record
        raise ValueError("没有找到该任务")

    def record_file_content_verification(
        self, task_id: str, step_index: int, verification: dict,
    ) -> dict:
        """Persist a bounded content check tied to the current owner-approved file batch."""
        if not isinstance(verification, dict):
            raise ValueError("文件内容核验结果必须是对象")
        if verification.get("status") not in {"matched", "not_matched", "inconclusive"}:
            raise ValueError("文件内容核验状态无效")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            expectation = step.get("file_content_expectation")
            if not isinstance(expectation, dict) or expectation.get("id") != verification.get("expectation_id"):
                raise ValueError("文件内容验收标准已变化，拒绝记录过期核验")
            batches = step.get("owner_approved_repair_batches", [])
            batch = batches[-1] if isinstance(batches, list) and batches else None
            path = verification.get("path")
            digest = verification.get("current_sha256")
            approved_file = next(
                (item for item in batch.get("files", [])
                 if isinstance(item, dict) and item.get("path") == path
                 and item.get("write_status") == "written"),
                None,
            ) if isinstance(batch, dict) else None
            if (
                not isinstance(batch, dict)
                or batch.get("batch_id") != verification.get("batch_id")
                or batch.get("status") != "verified"
                or path != expectation.get("path")
                or not isinstance(approved_file, dict)
                or not isinstance(digest, str)
                or digest != approved_file.get("proposed_sha256")
            ):
                raise ValueError("主人审批文件批次、文件路径或当前哈希已变化，拒绝记录核验")
            record = {
                "id": uuid.uuid4().hex[:12],
                "status": verification["status"],
                "path": str(verification.get("path", ""))[:300],
                "expectation_id": expectation["id"],
                "batch_id": batch.get("batch_id"),
                "current_sha256": verification.get("current_sha256"),
                "verified_at": self._now(),
                "method": "owner_confirmed_case_insensitive_whitespace_normalized_substring",
                "owner_expectation_confirmed": True,
                "read_only": True,
                "task_completion_authorized": False,
            }
            records = step.setdefault("file_content_verifications", [])
            records.append(record)
            step["file_content_verifications"] = records[-10:]
            step.setdefault("status_history", []).append({
                "type": "file_content_verification_recorded",
                "verification_id": record["id"],
                "verification_status": record["status"],
                "at": record["verified_at"],
            })
            step["status_history"] = step["status_history"][-100:]
            task["updated_at"] = record["verified_at"]
            self._write(tasks)
            return record
        raise ValueError("没有找到该任务")

    def verify_browser_evidence(
        self, task_id: str, step_index: int,
    ) -> dict:
        """Compare latest browser evidence with a criterion confirmed through the owner UI."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务 ID 必须是非空文本")
        if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
            raise ValueError("步骤编号必须是正整数")
        tasks = self._read()
        for task in tasks:
            if task.get("id") != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            records = step.get("browser_evidence", [])
            latest = records[-1] if records and isinstance(records[-1], dict) else None
            recorded_at = self._now()
            expectation = step.get("browser_expectation")
            owner_confirmed = (
                isinstance(expectation, dict)
                and expectation.get("source") == "owner_desktop_confirmation"
                and expectation.get("owner_confirmed") is True
                and isinstance(expectation.get("text"), str)
                and bool(expectation.get("text").strip())
            )
            expected = expectation["text"] if owner_confirmed else ""
            if not owner_confirmed:
                status, evidence_id, truncated = "inconclusive", None, False
                reason = "尚无主人在桌面任务中心明确确认的验收文本"
            elif latest is None or not isinstance(latest.get("evidence"), str):
                status, evidence_id, truncated = "inconclusive", None, False
                reason = "没有可供核验的浏览器复查证据"
            else:
                observed = latest["evidence"]
                truncated = bool(latest.get("truncated"))
                evidence_id = latest.get("id")
                matched = expected.casefold() in " ".join(observed.split()).casefold()
                if matched:
                    status = "matched"
                    reason = "最新复查证据包含预期文本；这只证明文本匹配，不证明业务动作已完成"
                elif truncated:
                    status = "inconclusive"
                    reason = "最新复查证据已截断，未找到预期文本不能据此判定失败"
                else:
                    status = "not_matched"
                    reason = "最新复查证据未包含预期文本"
            result = {
                "id": uuid.uuid4().hex[:12], "status": status,
                "method": "case_insensitive_whitespace_normalized_substring",
                "expected_text": expected, "expectation_id": expectation.get("id") if owner_confirmed else None,
                "expectation_source": expectation.get("source") if owner_confirmed else None,
                "evidence_id": evidence_id,
                "evidence_truncated": truncated, "reason": reason,
                "recorded_at": recorded_at,
                "task_step_status_changed": False, "browser_actions_performed": False,
                "external_evidence_untrusted": True, "owner_confirmation_required": True,
                "expectation_owner_confirmed": owner_confirmed,
            }
            verifications = step.setdefault("browser_verifications", [])
            verifications.append(result)
            step["browser_verifications"] = verifications[-10:]
            history = step.setdefault("status_history", [])
            history.append({
                "type": "browser_evidence_verification_recorded",
                "verification_id": result["id"], "verification_status": status,
                "at": recorded_at,
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = recorded_at
            self._write(tasks)
            return result
        raise ValueError("没有找到该任务")

    @_serialize_attempt_start
    def start_step_attempt(
        self, task_id: str, step_index: int, input_summary: str | None = None,
    ) -> dict:
        """Persist an execution attempt and a bounded, non-sensitive input summary."""
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task["steps"] if item["index"] == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            if step["status"] != "in_progress":
                raise ValueError("只有 in_progress 步骤才能开始执行尝试")
            if input_summary is not None and (
                not isinstance(input_summary, str) or not input_summary.strip()
            ):
                raise ValueError("执行输入摘要必须是非空文本")
            safe_input_summary = (
                input_summary.strip() if input_summary is not None
                else str(step.get("description", "")).strip()
            )[:1000]
            unfinished = self._unfinished_step_dependencies(task, step)
            if unfinished:
                indices = "、".join(str(index) for index in unfinished)
                raise ValueError(f"前置步骤尚未由主人确认完成：{indices}")
            attempts = step.setdefault("execution_attempts", [])
            if any(item.get("status") == "running" for item in attempts):
                raise ValueError("该步骤已有未结束的执行尝试")
            previous = attempts[-1] if attempts else None
            if previous and previous.get("status") == "interrupted":
                authorization = previous.get("retry_authorization")
                if not isinstance(authorization, dict) or authorization.get("consumed_at"):
                    raise ValueError("中断后的重试必须先由主人记录外部状态核对并明确授权")
            attempt = {
                "id": uuid.uuid4().hex[:12],
                "started_at": self._now(),
                "status": "running",
                "input_summary": safe_input_summary,
            }
            if previous and previous.get("status") == "interrupted":
                authorization["consumed_at"] = attempt["started_at"]
                authorization["consumed_by_attempt_id"] = attempt["id"]
            attempts.append(attempt)
            task["scheduler_cursor"] = step_index
            task["global_scheduler_last_started_at"] = attempt["started_at"]
            step["execution_attempts"] = attempts[-50:]
            history = step.setdefault("status_history", [])
            history.append({
                "type": "attempt_started", "attempt_id": attempt["id"],
                "at": attempt["started_at"],
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = self._now()
            self._write(tasks)
            return attempt
        raise ValueError("没有找到该任务")

    def finish_step_attempt(
        self, task_id: str, step_index: int, attempt_id: str,
        outcome: str, summary: str, tool_events: list[dict] | None = None,
    ) -> dict:
        """Close an attempt and persist bounded tool-call outcomes without completing its step."""
        allowed = {"reported", "blocked", "failed", "interrupted"}
        if outcome not in allowed:
            raise ValueError("执行尝试结果仅允许 reported、blocked、failed、interrupted")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("执行尝试摘要不能为空")
        if tool_events is None:
            tool_events = []
        if not isinstance(tool_events, list):
            raise ValueError("工具事件必须是列表")
        safe_events = []
        for event in tool_events[:20]:
            if not isinstance(event, dict):
                raise ValueError("工具事件必须是对象")
            name, status = event.get("tool_name"), event.get("status")
            result_length = event.get("result_length", 0)
            error_type = event.get("error_type")
            if not isinstance(name, str) or not name.strip() or not isinstance(status, str):
                raise ValueError("工具事件缺少有效工具名或状态")
            if status not in {"success", "failed"}:
                raise ValueError("工具事件状态仅允许 success 或 failed")
            if isinstance(result_length, bool) or not isinstance(result_length, int) or result_length < 0:
                raise ValueError("工具事件 result_length 必须是非负整数")
            if error_type is not None and not isinstance(error_type, str):
                raise ValueError("工具事件 error_type 必须是文本")
            safe_event = {
                "tool_name": name.strip()[:80],
                "status": status,
                "result_length": result_length,
            }
            if error_type:
                safe_event["error_type"] = error_type[:80]
            evidence = event.get("result_evidence")
            if evidence is not None:
                if not isinstance(evidence, dict):
                    raise ValueError("工具结果证据必须是对象")
                kind = evidence.get("kind", "tool_return")
                if not isinstance(kind, str):
                    raise ValueError("工具结果证据 kind 必须是文本")
                safe_evidence = {"kind": kind[:40]}
                for key in ("result_status", "target", "path"):
                    value = evidence.get(key)
                    if value is not None:
                        if not isinstance(value, str):
                            raise ValueError(f"工具结果证据 {key} 必须是文本")
                        safe_evidence[key] = value[:240]
                for key in ("url", "final_url", "requested_destination"):
                    value = evidence.get(key)
                    if value is not None:
                        safe_url = _safe_evidence_url(value)
                        if safe_url is not None:
                            safe_evidence[key] = safe_url
                title = evidence.get("title")
                if title is not None:
                    if not isinstance(title, str):
                        raise ValueError("工具结果证据 title 必须是文本")
                    safe_evidence["title"] = title[:300]
                for key in (
                    "content_chars", "link_count", "control_count", "http_status",
                    "file_count", "matched_count", "mismatch_count",
                ):
                    value = evidence.get(key)
                    if value is not None:
                        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                            raise ValueError(f"工具结果证据 {key} 必须是非负整数")
                        safe_evidence[key] = value
                for key in ("content_truncated", "controls_truncated"):
                    value = evidence.get(key)
                    if value is not None:
                        if not isinstance(value, bool):
                            raise ValueError(f"工具结果证据 {key} 必须是布尔值")
                        safe_evidence[key] = value
                for key in ("sha256", "before_sha256", "after_sha256",
                            "current_sha256", "proposed_sha256"):
                    value = evidence.get(key)
                    if value is not None:
                        if not isinstance(value, str) or len(value) != 64 or any(
                            char not in "0123456789abcdef" for char in value.lower()
                        ):
                            raise ValueError(f"工具结果证据 {key} 必须是 SHA-256")
                        safe_evidence[key] = value.lower()
                exit_code = evidence.get("exit_code")
                if exit_code is not None:
                    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
                        raise ValueError("工具结果证据 exit_code 必须是整数或 null")
                    safe_evidence["exit_code"] = exit_code
                duration = evidence.get("duration_seconds")
                if duration is not None:
                    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
                        raise ValueError("工具结果证据 duration_seconds 必须是数字")
                    try:
                        normalized_duration = float(duration)
                    except (OverflowError, TypeError, ValueError):
                        normalized_duration = 86400.0
                    if not math.isfinite(normalized_duration) or normalized_duration < 0:
                        normalized_duration = 86400.0
                    safe_evidence["duration_seconds"] = min(normalized_duration, 86400.0)
                write_performed = evidence.get("write_performed")
                if write_performed is not None:
                    if not isinstance(write_performed, bool):
                        raise ValueError("工具结果证据 write_performed 必须是布尔值")
                    safe_evidence["write_performed"] = write_performed
                safe_event["result_evidence"] = safe_evidence
            safe_events.append(safe_event)
        successful_returns = sum(item["status"] == "success" for item in safe_events)
        failed_calls = sum(item["status"] == "failed" for item in safe_events)
        seen_failure = False
        later_success_after_failure = False
        for event in safe_events:
            if event["status"] == "failed":
                seen_failure = True
            elif event["status"] == "success" and seen_failure:
                later_success_after_failure = True
        tool_call_assessment = {
            "call_count": len(safe_events),
            "successful_returns": successful_returns,
            "failed_calls": failed_calls,
            "later_success_after_failure": later_success_after_failure,
        }
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task["steps"] if item["index"] == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            attempt = next(
                (item for item in step.get("execution_attempts", []) if item.get("id") == attempt_id),
                None,
            )
            if attempt is None:
                raise ValueError("执行尝试不存在")
            if attempt.get("status") != "running":
                raise ValueError("执行尝试已经结束")
            ended_at = self._now()
            safe_summary = summary.strip()[:1000]
            attempt.update({
                "ended_at": ended_at,
                "status": outcome,
                "summary": safe_summary,
                "tool_events": safe_events,
                "tool_call_assessment": tool_call_assessment,
            })
            if outcome == "reported":
                # Persist the step report in the same write that closes its
                # attempt, so a late/duplicate attempt cannot overwrite a newer result.
                step["last_result"] = safe_summary[:4000]
                step["result_updated_at"] = ended_at
                step["last_result_attempt_id"] = attempt_id
            history = step.setdefault("status_history", [])
            if outcome == "reported":
                history.append({
                    "type": "execution_report", "attempt_id": attempt_id,
                    "at": ended_at,
                })
            history.append({
                "type": "attempt_finished", "attempt_id": attempt_id,
                "outcome": outcome, "summary": safe_summary,
                "at": ended_at,
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = ended_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def list_unfinished_attempts(self, task_id: str | None = None) -> list[dict]:
        """List persisted running attempts without changing or retrying them."""
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
            raise ValueError("任务 ID 不能为空")
        matches = []
        for task in self._read():
            if task_id is not None and task["id"] != task_id:
                continue
            for step in task.get("steps", []):
                for attempt in step.get("execution_attempts", []):
                    if attempt.get("status") == "running":
                        matches.append({
                            "task_id": task["id"],
                            "goal": task.get("goal", ""),
                            "step_index": step["index"],
                            "step_description": step.get("description", ""),
                            **attempt,
                        })
        return matches

    def interrupt_step_attempt(
        self, task_id: str, step_index: int, attempt_id: str, summary: str
    ) -> dict:
        """Owner-reviewed closure for an attempt left running by a process exit."""
        return self.finish_step_attempt(
            task_id, step_index, attempt_id, "interrupted", summary
        )

    @_serialize_attempt_start
    def authorize_interrupted_retry(
        self, task_id: str, step_index: int, attempt_id: str, reconciliation: str,
    ) -> dict:
        """Record owner reconciliation of external effects and authorize one retry."""
        if not isinstance(reconciliation, str) or not 20 <= len(reconciliation.strip()) <= 1000:
            raise ValueError("重试前外部状态核对说明必须为 20 到 1000 个字符")
        tasks = self._read()
        for task in tasks:
            if task["id"] != task_id:
                continue
            step = next((item for item in task.get("steps", []) if item.get("index") == step_index), None)
            if step is None:
                raise ValueError("步骤编号不存在")
            if step.get("status") != "in_progress":
                raise ValueError("只有 in_progress 步骤才能授权重试")
            attempts = step.get("execution_attempts", [])
            if any(item.get("status") == "running" for item in attempts):
                raise ValueError("仍有执行尝试处于 running，不能授权重试")
            latest = attempts[-1] if attempts else None
            if not latest or latest.get("id") != attempt_id or latest.get("status") != "interrupted":
                raise ValueError("只能为最近一次 interrupted 尝试授权重试")
            if isinstance(latest.get("retry_authorization"), dict):
                raise ValueError("该中断尝试已经获得过重试授权")
            authorized_at = self._now()
            authorization = {
                "authorized_at": authorized_at,
                "reconciliation": reconciliation.strip()[:1000],
                "consumed_at": None,
                "consumed_by_attempt_id": None,
            }
            latest["retry_authorization"] = authorization
            history = step.setdefault("status_history", [])
            history.append({
                "type": "interrupted_retry_authorized",
                "attempt_id": attempt_id,
                "at": authorized_at,
                "reconciliation": reconciliation.strip()[:1000],
            })
            step["status_history"] = history[-100:]
            task["updated_at"] = authorized_at
            self._write(tasks)
            return task
        raise ValueError("没有找到该任务")

    def global_ready_steps(self, limit: int = 100) -> list[dict]:
        """Return a read-only, priority-aware queue of executable steps across tasks.

        Within a priority tier, tasks least recently started are considered first.
        Per-task scheduler cursors continue to rotate independent branches.
        Steps awaiting owner review or retry authorization are never queued.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("全局队列数量必须在 1 到 100 之间")
        priority_rank = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
        candidates = []
        for task in self.list_tasks(limit=100):
            steps = task.get("steps", [])
            if not isinstance(steps, list) or not steps:
                continue
            # Untouched plans must be reviewed by the owner before execution.
            if task.get("status") == "pending" and all(
                isinstance(item, dict)
                and item.get("status") == "pending"
                and not item.get("execution_attempts")
                for item in steps
            ):
                continue
            by_index = {
                item.get("index"): item for item in steps if isinstance(item, dict)
            }
            cursor = task.get("scheduler_cursor")
            ready = [
                item for item in steps
                if isinstance(item, dict)
                and item.get("status") in {"pending", "in_progress"}
                and all(
                    by_index.get(dep, {}).get("status") == "completed"
                    for dep in item.get("depends_on", [])
                )
            ]
            if isinstance(cursor, int) and not isinstance(cursor, bool):
                ready.sort(key=lambda item: (
                    item.get("index", 0) <= cursor, item.get("index", 0),
                ))
            for ready_position, step in enumerate(ready):
                attempts = step.get("execution_attempts", [])
                if not isinstance(attempts, list):
                    attempts = []
                if any(
                    isinstance(item, dict) and item.get("status") == "running"
                    for item in attempts
                ):
                    continue
                latest = attempts[-1] if attempts and isinstance(attempts[-1], dict) else None
                latest_status = latest.get("status") if latest else None
                if latest_status in {"reported", "failed", "blocked", "running"}:
                    continue
                retry_authorized = False
                if latest_status == "interrupted":
                    authorization = latest.get("retry_authorization")
                    retry_authorized = (
                        isinstance(authorization, dict)
                        and bool(authorization.get("reconciliation"))
                        and not authorization.get("consumed_at")
                    )
                    if not retry_authorized:
                        continue
                elif latest_status is not None:
                    # Unknown attempt states require inspection, not optimistic execution.
                    continue
                priority = task.get("priority", "normal")
                if priority not in priority_rank:
                    priority = "normal"
                candidates.append({
                    "task_id": task.get("id"),
                    "goal": str(task.get("goal", "未命名任务"))[:120],
                    "task_priority": priority,
                    "task_status": task.get("status", "unknown"),
                    "step_index": step.get("index"),
                    "step_description": str(step.get("description", "未命名步骤"))[:160],
                    "step_status": step.get("status"),
                    "depends_on": list(step.get("depends_on", [])),
                    "latest_attempt_status": latest_status,
                    "retry_authorized": retry_authorized,
                    "last_started_at": task.get("global_scheduler_last_started_at"),
                    "_created_at": task.get("created_at", ""),
                    "_ready_position": ready_position,
                })
        candidates.sort(key=lambda item: (
            priority_rank[item["task_priority"]],
            item["last_started_at"] or "",
            item["_created_at"],
            item["task_id"] or "",
            item["_ready_position"],
        ))
        for item in candidates:
            item.pop("_created_at", None)
            item.pop("_ready_position", None)
        return candidates[:limit]

    def resume(self, task_id: str) -> dict:
        """Return the next actionable step while exposing independent ready work."""
        task = self.get(task_id)
        steps = task.get("steps", [])
        by_index = {item.get("index"): item for item in steps}
        ready = [
            step for step in steps
            if step.get("status") in {"pending", "in_progress"}
            and all(
                by_index.get(dependency, {}).get("status") == "completed"
                for dependency in step.get("depends_on", [])
            )
        ]
        cursor = task.get("scheduler_cursor")
        if isinstance(cursor, int) and not isinstance(cursor, bool):
            ready.sort(key=lambda step: (step.get("index", 0) <= cursor, step.get("index", 0)))
        task["ready_steps"] = ready
        task["next_step"] = next(
            (step for step in steps if step.get("status") != "completed"), None
        )
        return task
