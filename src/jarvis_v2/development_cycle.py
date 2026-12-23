"""Read-only lifecycle evaluation for the JARVIS development loop."""
from __future__ import annotations
from typing import Any


def evaluate_development_cycle(step: dict[str, Any], repair_batches: list[dict[str, Any]] | None = None,
                               approval_status: str | None = None) -> dict[str, Any]:
    """Derive a conservative lifecycle state without mutating task or repair evidence."""
    if not isinstance(step, dict):
        raise ValueError("step 必须是对象")
    if repair_batches is None:
        repair_batches = []
    if not isinstance(repair_batches, list) or any(not isinstance(item, dict) for item in repair_batches):
        raise ValueError("repair_batches 必须是对象列表")
    if approval_status not in {None, "awaiting_owner_approval", "approved"}:
        raise ValueError("approval_status 无效")
    def result(status: str, reason: str) -> dict[str, Any]:
        return {"status": status, "reason": reason, "read_only": True, "task_mutation": False,
                "automatic_execution": False, "automatic_retry": False}
    if step.get("status") == "blocked":
        return result("blocked", str(step.get("block_reason") or "任务步骤已阻塞。"))
    for batch in repair_batches:
        files = [item for item in batch.get("files", []) if isinstance(item, dict)]
        file_states = {item.get("state") for item in files}
        reconciliations = {item.get("reconciliation") for item in files}
        if (file_states & {"write_failed", "write_started_unconfirmed"}
                or reconciliations & {"conflict", "missing", "unreadable_or_unsafe_path"}
                or ("matches_proposed" in reconciliations
                    and reconciliations & {"matches_expected", "matches_expected_absent"})):
            return result("partial_write", "恢复批次存在失败、未确认、冲突或混合文件状态；必须先核对现场。")
        verification = batch.get("verification")
        if not isinstance(verification, dict):
            return result("needs_recovery", "批次缺少完整验证结果或尚未结束；不得推断验证通过。")
        state = verification.get("status")
        if state in {"timeout", "verification_timeout"}:
            return result("verification_timeout", "测试验证超时，不能视为通过。")
        if state in {"failed", "verification_failed"}:
            return result("verification_failed", "测试验证失败，保留现场并先调查。")
        if state not in {"passed", "success", "verified"} or verification.get("exit_code") != 0:
            return result("needs_recovery", "批次验证证据不完整或未通过；需要主人核对恢复记录。")
        return result("needs_recovery", "验证事件存在，但批次仍处于未完成恢复状态；先核对批次生命周期。")
    repairs = step.get("owner_approved_repairs", [])
    if isinstance(repairs, list):
        for repair in reversed(repairs):
            if not isinstance(repair, dict):
                continue
            status, verification_status = repair.get("status"), repair.get("verification_status")
            if status == "verification_timeout" or verification_status == "timeout":
                return result("verification_timeout", "最近一次获批修复的测试验证超时。")
            if status == "verification_failed" or verification_status == "failed":
                return result("verification_failed", "最近一次获批修复的测试验证失败。")
            if status in {"verified", "success"} and verification_status in {"passed", "success", "verified"} and repair.get("exit_code") == 0:
                return result("verified", "获批修复具有测试通过及零退出码证据。")
            if status in {"verified", "success"}:
                return result("needs_recovery", "修复记录标记为 verified，但缺少测试通过或零退出码证据；拒绝提升为已验证。")
            if status in {"partial_write_failure", "write_failed"}:
                return result("partial_write", "获批修复记录显示写入失败或部分写入。")
            if status in {"verification_error", "preflight_failed"}:
                return result("needs_recovery", "获批修复尚无有效的成功验证证据。")
    attempts = step.get("execution_attempts", [])
    if isinstance(attempts, list) and attempts:
        latest = attempts[-1] if isinstance(attempts[-1], dict) else {}
        state = latest.get("status")
        if state == "running":
            return result("executing", "当前步骤存在运行中的执行尝试。")
        if state == "blocked":
            return result("blocked", "最近一次执行尝试因阻塞而结束；先处理阻塞原因。")
        if state in {"interrupted", "unknown", "failed"}:
            return result("needs_recovery", "最近一次执行尝试中断、失败或状态未知，需要核对副作用和执行结果。")
        if state == "reported":
            verification = latest.get("verification")
            if not isinstance(verification, dict):
                return result("verifying", "执行尝试已返回报告，但验证结果尚未持久化；需要重新核验。")
            verification_state = verification.get("status")
            if verification_state in {"verification_failed", "failed"}:
                return result("verification_failed", "持久化的执行证据核验结果为失败。")
            if verification_state in {"verification_timeout", "timeout"}:
                return result("verification_timeout", "持久化的执行证据核验结果为超时。")
            if verification_state in {"needs_review", "blocked", "error"}:
                return result("needs_recovery", "执行证据核验未通过或需要人工调查。")
            return result("verifying", "执行证据核验结果已持久化；仍需主人复核并确认步骤完成。")
    if approval_status == "awaiting_owner_approval":
        return result("awaiting_owner_approval", "提案等待主人审阅；尚未执行。")
    if approval_status == "approved":
        return result("approved", "主人已批准提案；批准本身不代表已经执行。")
    if step.get("status") == "completed" and step.get("completion_evidence"):
        return result("verified", "任务步骤已由主人使用完成证据确认。")
    return result("planned", "当前只有计划或步骤状态，尚无可证明执行完成的证据。")
