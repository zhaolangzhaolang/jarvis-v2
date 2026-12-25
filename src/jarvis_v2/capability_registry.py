"""Owner-controlled capability catalog with version-bound verification records."""
from __future__ import annotations

import hashlib
import json
import math
import re
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

STATUSES = {"planned", "available", "degraded", "retired"}


class CapabilityRegistry:
    """Persist capability metadata; only explicit owner approval activates a capability."""

    def __init__(self, home: str | Path | None = None) -> None:
        configured = home if home is not None else os.getenv("JARVIS_HOME")
        root = Path(configured or Path.home() / ".jarvis-v2").expanduser()
        self.path = root / "capabilities.json"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法读取能力清单：{exc}") from exc
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise RuntimeError("能力清单格式无效；未覆盖原文件")
        return data

    def _write(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="capabilities-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(items, stream, ensure_ascii=False, indent=2)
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

    @staticmethod
    def _validate_id(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
            raise ValueError("能力 ID 必须为 1 到 80 个字符")
        return value.strip()

    def list_capabilities(self, limit: int = 100) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("能力清单条数必须在 1 到 200 之间")
        return sorted(self._read(), key=lambda item: item.get("updated_at", ""), reverse=True)[:limit]

    def get(self, capability_id: str) -> dict:
        key = self._validate_id(capability_id)
        item = next((entry for entry in self._read() if entry.get("capability_id") == key), None)
        if item is None:
            raise ValueError("没有找到该能力")
        return item

    def register(
        self, capability_id: str, name: str, version: str, acceptance_checks: list[str],
        *, proposal_id: str = "", dependencies: list[str] | None = None,
    ) -> dict:
        key = self._validate_id(capability_id)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise ValueError("能力名称不能为空且不能超过 160 个字符")
        if not isinstance(version, str) or not version.strip() or len(version.strip()) > 40:
            raise ValueError("能力版本不能为空且不能超过 40 个字符")
        if (not isinstance(acceptance_checks, list) or not acceptance_checks
                or len(acceptance_checks) > 20
                or any(not isinstance(x, str) or not x.strip() or len(x.strip()) > 240 for x in acceptance_checks)):
            raise ValueError("验收测试目标必须是 1 到 20 条非空文本")
        if dependencies is None:
            dependencies = []
        if (not isinstance(dependencies, list) or len(dependencies) > 30
                or any(not isinstance(x, str) or not x.strip() for x in dependencies)
                or key in dependencies or len(set(dependencies)) != len(dependencies)):
            raise ValueError("依赖必须是去重后的能力 ID 列表，且不能依赖自身")
        if not isinstance(proposal_id, str) or len(proposal_id) > 240:
            raise ValueError("提案关联必须是文本且不能超过 240 个字符")
        items = self._read()
        now = self._now()
        item = next((entry for entry in items if entry.get("capability_id") == key), None)
        if item is None:
            item = {
                "capability_id": key, "created_at": now, "status": "planned",
                "verification_status": "not_verified", "verification_history": [],
            }
            items.append(item)
        elif (
            item.get("version") != version.strip()
            or item.get("acceptance_checks") != [x.strip() for x in acceptance_checks]
            or item.get("dependencies") != list(dict.fromkeys(x.strip() for x in dependencies))
        ):
            # Verification belongs to the exact version, test set, and dependency set.
            item["status"] = "planned"
            item["verification_status"] = "not_verified"
            item["last_verified_at"] = None
            item["owner_approved_at"] = None
            item["verification"] = None
            for field in (
                "runtime_module_path", "runtime_module_sha256",
                "runtime_tool_name", "runtime_tool_description",
            ):
                item.pop(field, None)
        item.update({
            "name": name.strip(), "version": version.strip(),
            "proposal_id": proposal_id.strip() or None,
            "dependencies": list(dict.fromkeys(x.strip() for x in dependencies)),
            "acceptance_checks": [x.strip() for x in acceptance_checks],
            "updated_at": now,
        })
        self._write(items)
        return item

    def link_proposal(self, capability_id: str, name: str, proposal_id: str) -> dict:
        """Link a growth proposal without inventing acceptance checks or changing approval."""
        key = self._validate_id(capability_id)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise ValueError("能力名称不能为空且不能超过 160 个字符")
        if not isinstance(proposal_id, str) or not proposal_id.strip() or len(proposal_id.strip()) > 240:
            raise ValueError("提案关联必须是 1 到 240 个字符")
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == key), None)
        now = self._now()
        if item is None:
            item = {
                "capability_id": key, "name": name.strip(), "status": "planned",
                "version": "unplanned", "proposal_id": proposal_id.strip(),
                "proposal_history": [proposal_id.strip()], "dependencies": [],
                "acceptance_checks": [], "verification_status": "not_verified",
                "verification": None, "verification_history": [],
                "last_verified_at": None, "owner_approved_at": None,
                "created_at": now, "updated_at": now,
            }
            items.append(item)
        else:
            history = item.setdefault("proposal_history", [])
            previous_proposal = item.get("proposal_id")
            if previous_proposal and previous_proposal not in history:
                history.append(previous_proposal)
            if proposal_id.strip() not in history:
                history.append(proposal_id.strip())
            item["proposal_history"] = history[-50:]
            item["proposal_id"] = proposal_id.strip()
            # Proposal linking must not alter an existing version, contract, verification, or approval.
            item["updated_at"] = now
        self._write(items)
        return item

    def link_development_task(self, capability_id: str, task_id: str) -> dict:
        """Associate a persisted development task without changing capability approval."""
        key = self._validate_id(capability_id)
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id.strip()) > 80:
            raise ValueError("开发任务 ID 无效")
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == key), None)
        if item is None:
            raise ValueError("没有找到该能力")
        previous = item.get("development_task_id")
        history = item.setdefault("development_task_history", [])
        if previous and previous not in history:
            history.append(previous)
        if task_id.strip() not in history:
            history.append(task_id.strip())
        item["development_task_id"] = task_id.strip()
        item["development_task_history"] = history[-50:]
        item["updated_at"] = self._now()
        self._write(items)
        return item

    def record_verification(
        self, capability_id: str, version: str, *, target: str, status: str,
        exit_code: int | None, duration_seconds: float, summary: str = "",
        task_id: str | None = None, step_index: int | None = None,
        execution_attempt_id: str | None = None,
    ) -> dict:
        if (task_id is None) != (step_index is None):
            raise ValueError("开发任务关联必须同时提供 task_id 和 step_index")
        if task_id is not None and (
            not isinstance(task_id, str) or not task_id.strip() or len(task_id.strip()) > 80
        ):
            raise ValueError("验收关联的开发任务 ID 无效")
        if task_id is not None and (
            not isinstance(execution_attempt_id, str)
            or not execution_attempt_id.strip()
            or len(execution_attempt_id.strip()) > 80
        ):
            raise ValueError("关联开发任务的验收必须提供真实执行尝试 ID")
        if task_id is None and execution_attempt_id is not None:
            raise ValueError("未关联开发任务时不能单独提供执行尝试 ID")
        if step_index is not None and (
            isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1
        ):
            raise ValueError("验收关联的开发任务步骤编号无效")
        item = self.get(capability_id)
        if task_id is not None and item.get("development_task_id") != task_id.strip():
            raise ValueError("验收任务必须与当前能力关联的开发任务一致")
        if version != item.get("version"):
            raise ValueError("验证版本与当前能力版本不一致；拒绝记录旧版本结果")
        if target not in item.get("acceptance_checks", []):
            raise ValueError("测试目标不在该能力登记的验收清单中")
        if status not in {"passed", "failed", "timeout"}:
            raise ValueError("测试状态仅允许 passed、failed、timeout")
        if (isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float))
                or not math.isfinite(duration_seconds) or duration_seconds < 0):
            raise ValueError("测试耗时必须是有限的非负数字")
        if duration_seconds > 300:
            status = "timeout"
        valid_exit_code = isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code == 0
        if status == "passed" and (not valid_exit_code or duration_seconds > 300):
            status = "failed" if duration_seconds <= 300 else "timeout"
        items = self._read()
        stored = next(entry for entry in items if entry["capability_id"] == capability_id)
        now = self._now()
        report = {
            "version": version, "target": target, "status": status,
            "exit_code": exit_code, "duration_seconds": float(duration_seconds),
            "summary": str(summary)[:1000], "verified_at": now,
        }
        if task_id is not None and step_index is not None:
            report["task_id"] = task_id.strip()
            report["step_index"] = step_index
            report["execution_attempt_id"] = execution_attempt_id.strip()
        if status in {"failed", "timeout"}:
            report["follow_up"] = {
                "status": "investigation_required",
                "next_action": (
                    "检查本次测试输出、失败测试标识和相关源码；"
                    "先复现并确认根因，再制定最小修复。"
                    if status == "failed" else
                    "检查测试最后进度与耗时瓶颈；先定位超时原因，不得将超时视为通过。"
                ),
                "root_cause_verified": False,
            }
        stored.setdefault("verification_history", []).append(report)
        stored["verification_history"] = stored["verification_history"][-50:]
        stored["verification"] = report
        stored["verification_status"] = "passed" if status == "passed" and valid_exit_code else status
        stored["last_verified_at"] = now
        stored["updated_at"] = now
        # A fresh verification never grants availability by itself.
        if stored.get("status") == "available" and stored["verification_status"] != "passed":
            stored["status"] = "degraded"
            stored["owner_approved_at"] = None
        self._write(items)
        return stored

    def link_investigation_task(
        self, capability_id: str, version: str, *, target: str,
        execution_attempt_id: str, investigation_task_id: str,
    ) -> dict:
        """Bind an owner-reviewable investigation task to the exact failed verification."""
        for value, label in ((execution_attempt_id, "执行尝试 ID"),
                             (investigation_task_id, "调查任务 ID")):
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
                raise ValueError(f"{label}无效")
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == capability_id), None)
        if item is None:
            raise ValueError("没有找到该能力")
        report = item.get("verification") or {}
        follow_up = report.get("follow_up") or {}
        if (report.get("version") != version or report.get("target") != target
                or report.get("execution_attempt_id") != execution_attempt_id
                or report.get("status") not in {"failed", "timeout"}
                or follow_up.get("status") != "investigation_required"):
            raise ValueError("调查任务必须关联当前完全匹配的失败验收记录")
        existing = follow_up.get("investigation_task_id")
        if existing and existing != investigation_task_id.strip():
            raise ValueError("该失败验收已经关联其他调查任务")
        follow_up["investigation_task_id"] = investigation_task_id.strip()
        follow_up["investigation_task_status"] = "owner_review_required"
        report["follow_up"] = follow_up
        item["verification"] = report
        history = item.setdefault("verification_history", [])
        for entry in reversed(history):
            if (entry.get("execution_attempt_id") == execution_attempt_id
                    and entry.get("target") == target and entry.get("version") == version):
                entry["follow_up"] = dict(follow_up)
                break
        item["updated_at"] = self._now()
        self._write(items)
        return item

    def confirm_investigation_root_cause(
        self, capability_id: str, version: str, *, investigation_task_id: str,
        diagnosis: dict,
    ) -> dict:
        """Mirror an owner-confirmed, evidence-bound diagnosis onto its failed verification."""
        if (
            not isinstance(diagnosis, dict)
            or diagnosis.get("status") not in {
                "owner_confirmed_pending_registry_sync", "owner_confirmed",
            }
        ):
            raise ValueError("能力清单只接受已由主人确认且等待同步的结构化根因诊断")
        review = diagnosis.get("owner_review") or {}
        binding = diagnosis.get("evidence_binding") or {}
        if (review.get("status") != "approved"
                or not isinstance(review.get("note"), str) or not review["note"].strip()
                or not isinstance(review.get("reviewed_at"), str) or not review["reviewed_at"]):
            raise ValueError("根因诊断缺少有效的主人审阅记录")
        report_evidence = binding.get("test_report") or {}
        if (report_evidence.get("type") != "test_report"
                or report_evidence.get("exit_code") != 0
                or not isinstance(report_evidence.get("duration_seconds"), (int, float))
                or isinstance(report_evidence.get("duration_seconds"), bool)
                or not 0 <= report_evidence["duration_seconds"] <= 300
                or not isinstance(report_evidence.get("target"), str)
                or not report_evidence["target"]):
            raise ValueError("根因诊断缺少有效的结构化复现通过报告")
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == capability_id), None)
        if item is None:
            raise ValueError("没有找到该能力")
        if item.get("version") != version:
            raise ValueError("根因诊断版本与当前能力版本不一致")
        report = item.get("verification") or {}
        follow_up = report.get("follow_up") or {}
        if (report.get("version") != version
                or report.get("target") != binding.get("target")
                or report.get("execution_attempt_id") != binding.get("original_execution_attempt_id")
                or report.get("status") not in {"failed", "timeout"}
                or follow_up.get("status") != "investigation_required"
                or follow_up.get("investigation_task_id") != investigation_task_id
                or not binding.get("reproduction_execution_attempt_id")):
            raise ValueError("根因诊断未绑定当前能力的原始失败验收和调查任务")
        persisted_diagnosis = dict(diagnosis)
        persisted_diagnosis["status"] = "owner_confirmed"
        persisted_diagnosis["registry_sync"] = {
            "status": "succeeded",
            "completed_at": self._now(),
        }
        follow_up["root_cause_verified"] = True
        follow_up["root_cause_diagnosis"] = persisted_diagnosis
        follow_up["root_cause_reviewed_at"] = review["reviewed_at"]
        report["follow_up"] = follow_up
        item["verification"] = report
        history = item.setdefault("verification_history", [])
        for entry in reversed(history):
            if (entry.get("execution_attempt_id") == report.get("execution_attempt_id")
                    and entry.get("target") == report.get("target")
                    and entry.get("version") == version):
                entry["follow_up"] = dict(follow_up)
                break
        item["updated_at"] = self._now()
        self._write(items)
        return item

    def bind_runtime_module(
        self, capability_id: str, *, module_path: str, tool_name: str, description: str,
    ) -> dict:
        """Bind a local Python entrypoint; binding invalidates prior verification and approval."""
        key = self._validate_id(capability_id)
        if not isinstance(tool_name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", tool_name):
            raise ValueError("工具名称必须是 2 到 64 位小写字母、数字或下划线，且以字母开头")
        if not isinstance(description, str) or not description.strip() or len(description.strip()) > 240:
            raise ValueError("工具说明不能为空且不能超过 240 个字符")
        if not isinstance(module_path, str) or not module_path.strip() or len(module_path) > 240:
            raise ValueError("模块路径无效")
        from .workspace import workspace_root
        root = workspace_root()
        raw_capabilities_root = root / "capabilities"
        if raw_capabilities_root.is_symlink():
            raise ValueError("工作区 capabilities 目录不能是符号链接")
        capabilities_root = raw_capabilities_root.resolve()
        raw_candidate = root / module_path
        if raw_candidate.is_symlink():
            raise ValueError("能力模块不能是符号链接")
        candidate = raw_candidate.resolve()
        try:
            candidate.relative_to(capabilities_root)
        except ValueError as exc:
            raise ValueError("能力模块必须位于工作区 capabilities 目录内") from exc
        if candidate.suffix.lower() != ".py" or not candidate.is_file():
            raise ValueError("能力模块必须是 capabilities 目录内已存在的 .py 文件")
        if candidate.is_symlink():
            raise ValueError("能力模块不能是符号链接")
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == key), None)
        if item is None:
            raise ValueError("没有找到该能力")
        if any(
            entry.get("capability_id") != key and entry.get("runtime_tool_name") == tool_name
            for entry in items
        ):
            raise ValueError("该工具名称已绑定到其他能力")
        item.update({
            "runtime_module_path": candidate.relative_to(root).as_posix(),
            "runtime_module_sha256": digest,
            "runtime_tool_name": tool_name,
            "runtime_tool_description": description.strip(),
            "status": "planned",
            "verification_status": "not_verified",
            "verification": None,
            "last_verified_at": None,
            "owner_approved_at": None,
            "updated_at": self._now(),
        })
        self._write(items)
        return item

    def approve(self, capability_id: str, version: str) -> dict:
        key = self._validate_id(capability_id)
        items = self._read()
        item = next((entry for entry in items if entry.get("capability_id") == key), None)
        if item is None:
            raise ValueError("没有找到该能力")
        if item.get("version") != version:
            raise ValueError("批准版本与当前能力版本不一致")
        report = item.get("verification") or {}
        report_exit_code = report.get("exit_code")
        valid_report_exit = isinstance(report_exit_code, int) and not isinstance(report_exit_code, bool) and report_exit_code == 0
        report_duration = report.get("duration_seconds")
        valid_report_duration = (
            isinstance(report_duration, (int, float)) and not isinstance(report_duration, bool)
            and math.isfinite(report_duration) and 0 <= report_duration <= 300
        )
        if (item.get("verification_status") != "passed" or report.get("status") != "passed"
                or not valid_report_exit or not valid_report_duration):
            raise ValueError("当前版本尚无有效的通过验证；不能批准为 available")
        item["status"] = "available"
        item["owner_approved_at"] = self._now()
        item["updated_at"] = self._now()
        self._write(items)
        return item
