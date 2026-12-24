"""Persistent, local task plans with resumable step status."""
from __future__ import annotations

import json
import math
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


STATUSES = {"pending", "in_progress", "completed", "blocked"}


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
                {"index": index, "description": step.strip(), "status": "pending",
                 "depends_on": normalized_dependencies.get(index, []),
                 "status_history": [{"type": "status", "from": None, "to": "pending", "at": self._now()}]}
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
        allowed = {"test_report", "file_write"}
        if (
            not isinstance(required_evidence, list)
            or not required_evidence
            or any(
                not isinstance(item, str) or item not in allowed
                for item in required_evidence
            )
            or len(set(required_evidence)) != len(required_evidence)
        ):
            raise ValueError("证据要求只能是去重后的 test_report、file_write 非空列表")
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
            changed_at = self._now()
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
        """Mark a step complete while preserving the owner's completion evidence."""
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("完成确认必须提供非空的执行证据")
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
"""Persistent, local task plans with resumable step status."""
from __future__ import annotations

import json
import math
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


STATUSES = {"pending", "in_progress", "completed", "blocked"}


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
                {"index": index, "description": step.strip(), "status": "pending",
                 "depends_on": normalized_dependencies.get(index, []),
                 "status_history": [{"type": "status", "from": None, "to": "pending", "at": self._now()}]}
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
        allowed = {"test_report", "file_write"}
        if (
            not isinstance(required_evidence, list)
            or not required_evidence
            or any(
                not isinstance(item, str) or item not in allowed
                for item in required_evidence
            )
            or len(set(required_evidence)) != len(required_evidence)
        ):
            raise ValueError("证据要求只能是去重后的 test_report、file_write 非空列表")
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
            changed_at = self._now()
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
        """Mark a step complete while preserving the owner's completion evidence."""
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("完成确认必须提供非空的执行证据")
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
            attempt = {
                "id": uuid.uuid4().hex[:12],
                "started_at": self._now(),
                "status": "running",
                "input_summary": safe_input_summary,
            }
            attempts.append(attempt)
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
            attempt.update({
                "ended_at": ended_at,
                "status": outcome,
                "summary": summary.strip()[:1000],
                "tool_events": safe_events,
                "tool_call_assessment": tool_call_assessment,
            })
            history = step.setdefault("status_history", [])
            history.append({
                "type": "attempt_finished", "attempt_id": attempt_id,
                "outcome": outcome, "summary": summary.strip()[:1000],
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

    def resume(self, task_id: str) -> dict:
        task = self.get(task_id)
        task["next_step"] = next(
            (step for step in task["steps"] if step["status"] != "completed"), None
        )
        return task
