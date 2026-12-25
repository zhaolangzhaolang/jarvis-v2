"""Deterministic capability planning over the existing JARVIS tool registry."""
from __future__ import annotations
import re
from typing import Any

_RULES = {
    "memory": (("记忆", "回忆", "之前", "历史对话", "长期事实", "remember", "memory"), ("search_memory", "search_facts", "related_facts")),
    "file_read": (("读取文件", "查看文件", "检查文件", "读文件", "文件内容", "看看文件", "读一下文件", "打开文件", "读取 readme", "阅读 readme", "查看 readme", "打开 readme", "read file", "inspect file", "readme"), ("read_file", "inspect_file")),
    "file_search": (("搜索文件", "查找文件", "文件中", "代码中", "找文件", "搜索代码", "搜一下代码", "查找函数", "查找定义", "代码里有没有", "search files", "search code", "find function"), ("search_files", "workspace_evidence_brief")),
    "file_change": (("多文件", "多个文件", "multiple files", "核验文件", "验证文件", "文件哈希", "verify file", "file verification", "创建文件", "新建文件", "写入文件", "修改文件", "保存文件", "保存到文件", "生成文件", "输出文件", "写报告", "保存报告", "导出文件", "生成文档", "整理成文档", "整理为文档", "形成报告", "撰写报告", "markdown", "csv", "json", "导出为文本", "create file", "write file", "save to file", "write report", "export file"), ("inspect_file", "read_file", "preview_file_change", "prepare_repair_change", "prepare_repair_batch", "prepare_document_delivery", "verify_file_deliverables")),
    "project_analysis": (("分析项目", "项目结构", "代码结构", "静态分析", "查看项目目录", "列出项目文件", "项目有哪些文件", "仓库结构", "repo structure", "project directory", "list project files", "analyze project"), ("analyze_project", "workspace", "workspace_evidence_brief")),
    "testing": (("测试", "运行测试", "单元测试", "test", "pytest", "unittest"), ("run_tests",)),
    "repair": (("修复", "修改代码", "改代码", "修复代码", "代码变更", "代码修改", "开发能力", "能力开发", "实现能力", "bug", "故障"), ("inspect_file", "read_file", "analyze_project", "run_tests", "find_repair_experience", "find_repair_patterns", "create_repair_plan", "prepare_repair_change", "prepare_repair_batch", "verify_file_deliverables")),
    "task_management": (("任务", "步骤", "继续执行", "task", "step"), ("create_task", "list_tasks", "update_task_step")),
    "calculation": (("计算", "算一下", "求和", "乘以", "除以", "calculate"), ("calc",)),
    "time": (("现在几点", "当前时间", "今天日期", "时间", "time"), ("time",)),
    "clipboard": (("复制到剪贴板", "复制到剪切板", "放到剪贴板", "拷贝到剪贴板", "copy to clipboard", "copy this to clipboard"), ("copy_to_clipboard",)),
    "application_control": (("打开应用", "启动应用", "打开软件", "启动软件", "打开计算器", "启动计算器", "打开记事本", "启动记事本", "启动 windows 记事本", "启动 windows 计算器", "打开资源管理器", "open application", "launch application", "open app", "launch app", "open notepad", "open calculator"), ("list_applications", "open_application")),
    "browser": (("浏览器", "网页", "上网", "网站", "调研", "网页资料", "公开资料", "搜索网页", "查资料", "网上查", "网上搜索", "搜索互联网", "网络搜索", "search the web", "web search", "browser", "web page"), ("browser_navigate", "browser_inspect", "browser_inspect_controls", "prepare_browser_action_plan", "browser_click_link", "read_webpage", "open_url", "close_browser")),
}
_APPLICATION_ALIASES = (
    "记事本", "notepad", "计算器", "calculator", "资源管理器",
    "文件资源管理器", "file explorer", "explorer", "画图", "paint",
    "任务管理器", "task manager", "windows terminal",
)

# A Brain-generated evidence-gathering step is a distinct execution class.
# Keep it to inspection/retrieval tools even if its description contains
# words that would otherwise route to repair, application, or browser actions.
_READ_ONLY_EVIDENCE_TOOLS = {
    "workspace", "read_file", "search_files", "inspect_file", "analyze_project",
    "browser_inspect", "browser_inspect_controls", "get_browser_task_context",
    "verify_browser_evidence", "verify_file_deliverables",
    "verify_file_content_expectation", "search_memory", "search_facts",
    "related_facts", "time", "calc", "workspace_evidence_brief",
}


def _is_application_launch_request(normalized_goal: str) -> bool:
    """Recognize a launch verb paired with a supported Windows app alias."""
    explicit_request = any(
        phrase in normalized_goal
        for phrase in (
            "打开应用", "启动应用", "打开软件", "启动软件",
            "open application", "launch application", "open app", "launch app",
        )
    )
    if explicit_request:
        return True
    has_launch_verb = bool(re.search(
        r"(打开|启动|运行|调出|唤起|开启|open|launch|start|run)",
        normalized_goal,
    ))
    has_known_app = any(alias in normalized_goal for alias in _APPLICATION_ALIASES)
    return has_launch_verb and has_known_app


_UNAVAILABLE = {
    "email": ("邮件", "邮箱", "发邮件", "email", "gmail"),
    "calendar": ("日历", "会议", "日程", "calendar", "meeting"),
    "mobile": ("手机端", "安卓", "android", "ios", "iphone", "mobile app"),
}

class CapabilityPlanner:
    """Rank only registered tools; report known capability gaps explicitly."""
    def __init__(self, tool_registry: Any) -> None:
        self.tool_registry = tool_registry

    def plan(self, goal: str) -> dict:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("能力规划目标不能为空")
        specs = self.tool_registry.model_tool_specs()
        available = {
            item["function"]["name"]: item["function"]
            for item in specs
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
            and isinstance(item["function"].get("name"), str)
        }
        normalized = re.sub(r"\s+", " ", goal.casefold())
        application_request = _is_application_launch_request(normalized)
        ranked = []
        matched_categories = []
        for category, (keywords, tool_names) in _RULES.items():
            # "计算器" contains "计算"; don't misroute app-launch requests to calc.
            if category == "calculation" and application_request:
                continue
            hits = [word for word in keywords if word.casefold() in normalized]
            if category == "application_control" and application_request and not hits:
                hits = ["应用启动意图"]
            if not hits:
                continue
            candidates = [
                {"name": name, "description": str(available[name].get("description", ""))[:240]}
                for name in tool_names if name in available
            ]
            if candidates:
                matched_categories.append(category)
                ranked.append({"category": category, "score": len(hits),
                               "matched_keywords": hits[:5], "tools": candidates})
        ranked.sort(key=lambda item: (-item["score"], item["category"]))
        raw_extension_names = getattr(self.tool_registry, "_dynamic_tool_names", set())
        extension_names = set(raw_extension_names) if isinstance(raw_extension_names, (set, list, tuple)) else set()
        raw_extension_ids = getattr(self.tool_registry, "_dynamic_capability_ids", {})
        extension_ids = raw_extension_ids if isinstance(raw_extension_ids, dict) else {}
        extension_tools = [
            {
                "name": name,
                "capability_id": str(extension_ids.get(name, ""))[:80],
                "description": str(available[name].get("description", ""))[:240],
            }
            for name in sorted(extension_names & set(available))
        ]
        gaps = [
            capability for capability, words in _UNAVAILABLE.items()
            if any(word.casefold() in normalized for word in words)
            and capability not in {
                str(extension_ids.get(name, "")).casefold()
                for name in extension_names
            }
        ]
        return {
            "status": "routed" if ranked else "no_match",
            "goal": goal.strip(),
            "available_tool_names": sorted(available),
            "routes": ranked,
            "capability_gaps": gaps,
            "registered_capability_tools": extension_tools,
            "matched_categories": matched_categories,
            "note": "候选路由只提供给模型参考；实际调用仍须通过现有工具注册表和参数校验。未匹配的能力不得编造工具或伪称已执行。",
        }

    @staticmethod
    def prompt_context(plan: dict) -> str:
        lines = ["能力路由建议（由本地规则根据已注册工具生成，不是执行结果）："]
        if plan["routes"]:
            for route in plan["routes"]:
                names = ", ".join(item["name"] for item in route["tools"])
                lines.append(f"- {route['category']}：优先考虑 {names}（命中：{'、'.join(route['matched_keywords'])}）")
        else:
            lines.append("- 未识别到明确的本地工具路线；先判断是否属于普通问答或需要新增能力。")
        if plan["capability_gaps"]:
            lines.append("- 当前能力缺口：" + "、".join(plan["capability_gaps"]) + "；必须向主人说明，不能假装工具存在。")
        if plan.get("registered_capability_tools"):
            names = "、".join(item["name"] for item in plan["registered_capability_tools"])
            lines.append("- 已加载的主人批准扩展能力：" + names + "；这些工具已进入本轮运行时注册表，可按各自参数说明调用。")
        lines.append(plan["note"])
        return "\n".join(lines)

    @staticmethod
    def selected_tool_names(plan: dict, step: dict | None = None) -> list[str] | None:
        """Return a conservative tool allowlist, including step-level restrictions."""
        if isinstance(step, dict) and step.get("execution_policy") == "read_only_evidence":
            # Evidence collection can use any registered read-only inspection
            # tool; ordinary keyword routing may not recognize a model-authored
            # step description. The policy remains bounded by the hard allowlist.
            available = set(plan.get("available_tool_names", []))
            return sorted(available & _READ_ONLY_EVIDENCE_TOOLS)
        if isinstance(step, dict) and step.get("execution_policy") == "owner_approved_repair_proposal":
            # Capability implementation may prepare a single owner-reviewable
            # batch, but must not gain direct write or test execution tools.
            available = set(plan.get("available_tool_names", []))
            allowed = {
                "workspace", "read_file", "search_files", "inspect_file",
                "analyze_project", "prepare_repair_batch",
            }
            return sorted(available & allowed)
        if plan.get("status") != "routed":
            # A recognized unsupported capability must not fall through to
            # ask_jarvis's unrestricted-tool mode (None).
            if plan.get("capability_gaps"):
                return []
            return None
        names = {
            tool.get("name")
            for route in plan.get("routes", [])
            for tool in route.get("tools", [])
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        }
        names.update(
            item["name"] for item in plan.get("registered_capability_tools", [])
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        return sorted(names) if names else None
