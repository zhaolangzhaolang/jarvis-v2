"""Interactive first-run experience for JARVIS V2."""
from __future__ import annotations
import json
from . import __version__
from .brain import Brain
from .evolution import Evolution
from .memory import Memory
from .tools import ToolRegistry

SYSTEM = (
    "你是 JARVIS V2，一个由主人掌握方向和控制权的私人智能体。"
    "你的目标是解决实际问题、逐步获得新能力并持续进化。"
    "当需要当前时间、数学计算或理解项目代码时，优先调用提供的工具；不要编造工具结果。文件工具可读取和搜索工作区；只有主人明确要求修改时，才可调用 write_file。修改前必须调用 inspect_file 获取目标文件内容和精确 SHA-256，再调用 write_file；后者会自动备份；不得创建新文件或越出工作区。用户要求分析项目时，调用 analyze_project 获取静态结构报告；不得把静态扫描说成测试通过。"
    "运行测试时调用 run_tests；单次测试最多 5 分钟，超过即为 timeout 异常，绝不可报告为通过；失败或超时后应根据输出定位问题。只使用提供的工具，不要声称拥有其他电脑或网络操作能力。"
)

def ask_jarvis(brain: Brain, memory: Memory, tools: ToolRegistry, user_text: str) -> str:
    """Run a short model -> tool -> model loop; tools stay in the local registry."""
    memory.add("user", user_text)
    messages = [{"role": "system", "content": SYSTEM}, *memory.recent(20)]
    try:
        for _ in range(4):
            response = brain.complete(messages, tools.model_tool_specs())
            calls = response.get("tool_calls") or []
            if not calls:
                answer = response.get("content") or ""
                if not isinstance(answer, str):
                    answer = str(answer)
                memory.add("assistant", answer)
                return answer
            messages.append(response)
            for call in calls:
                call_id = call.get("id", "")
                function = call.get("function") or {}
                name = function.get("name", "")
                raw_args = function.get("arguments", "{}")
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    if not isinstance(arguments, dict):
                        raise ValueError("工具参数必须是 JSON 对象")
                    result = tools.call_from_model(name, arguments)
                except Exception as exc:
                    result = f"工具执行失败：{exc}"
                messages.append({"role": "tool", "tool_call_id": call_id, "content": str(result)})
        answer = "工具调用次数已达到本轮上限，请把任务拆小后再试。"
    except RuntimeError as exc:
        answer = str(exc)
    memory.add("assistant", answer)
    return answer

def create_upgrade_plan(brain: Brain, tools: ToolRegistry, evolution: Evolution, goal: str):
    """Analyze the workspace and save a reviewable, non-executing upgrade plan."""
    analysis = tools.call("analyze_project")
    plan_text = ""
    if brain.is_configured:
        prompt = (
            "请根据升级目标和项目静态分析报告，生成具体、分阶段、可执行的开发计划。"
            "列出优先级、任务拆分、可能涉及的模块、验收标准和风险。"
            "不要声称测试已运行，不要要求自动部署。使用简洁 Markdown。\n\n"
            f"升级目标：{goal}\n\n项目静态分析报告：\n{analysis}"
        )
        plan_text = brain.reply([
            {"role": "system", "content": "你是谨慎的资深软件架构师，输出务实的最小可交付计划。"},
            {"role": "user", "content": prompt},
        ])
    return evolution.plan(goal, analysis, plan_text)

def main() -> None:
    brain, memory, tools, evolution = Brain(), Memory(), ToolRegistry(), Evolution()
    print(f"JARVIS V2 v{__version__} 已启动。输入 /help 查看能力。")
    while True:
        try:
            user_text = input("\n主人> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nJARVIS: 我先待命。")
            break
        if not user_text:
            continue
        if user_text in {"/exit", "/quit"}:
            print("JARVIS: 我先待命。")
            break
        if user_text == "/help":
            print("命令：/help  /status  /time  /calc 表达式  /tools  /analyze  /workspace  /read 相对路径  /search 关键词  /upgrade 目标  /plan 目标  /test [测试文件名]  /exit")
            continue
        if user_text == "/status":
            print("JARVIS:", brain.status())
            print(f"记忆数据库：{memory.path}")
            print("可用工具：" + ", ".join(tools.names()))
            continue
        if user_text == "/tools":
            print("当前可用工具：" + ", ".join(tools.names()))
            continue
        if user_text == "/test" or user_text.startswith("/test "):\n            target = user_text[6:].strip() if user_text.startswith("/test ") else "all"\n            try:\n                print("JARVIS:", tools.call("run_tests", target))\n            except Exception as exc:\n                print(f"测试执行失败：{exc}")\n            continue\n        if user_text == "/test" or user_text.startswith("/test "):\n            target = user_text[6:].strip() if user_text.startswith("/test ") else "all"\n            try:\n                print("JARVIS:", tools.call("run_tests", target))\n            except Exception as exc:\n                print(f"测试执行失败：{exc}")\n            continue\n        if user_text == "/analyze":
            try:
                print("JARVIS:", tools.call("analyze_project"))
            except Exception as exc:
                print(f"项目分析失败：{exc}")
            continue
        if user_text == "/workspace":
            try:
                print("JARVIS:", tools.call("workspace"))
            except Exception as exc:
                print(f"工作区读取失败：{exc}")
            continue
        if user_text.startswith("/read "):
            try:
                print("JARVIS:", tools.call("read_file", user_text[6:]))
            except Exception as exc:
                print(f"文件读取失败：{exc}")
            continue
        if user_text.startswith("/search "):
            try:
                print("JARVIS:", tools.call("search_files", user_text[8:]))
            except Exception as exc:
                print(f"文件搜索失败：{exc}")
            continue
        if user_text == "/time":
            print("JARVIS:", tools.call("time"))
            continue
        if user_text.startswith("/calc "):
            try:
                print("JARVIS:", tools.call("calc", user_text[6:]))
            except Exception as exc:
                print(f"工具执行失败：{exc}")
            continue
        if user_text.startswith("/plan "):
            try:
                path = create_upgrade_plan(brain, tools, evolution, user_text[6:])
                print(f"JARVIS: 已完成项目分析并生成待审阅升级计划：{path}")
            except Exception as exc:
                print(f"升级计划生成失败：{exc}")
            continue
        if user_text.startswith("/upgrade "):
            try:
                path = evolution.propose(user_text[9:])
                print(f"JARVIS: 已生成待审阅升级提案：{path}")
            except Exception as exc:
                print(f"提案生成失败：{exc}")
            continue
        print("JARVIS:", ask_jarvis(brain, memory, tools, user_text))

if __name__ == "__main__":
    main()
