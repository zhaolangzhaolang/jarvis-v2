"""Interactive first-run experience for JARVIS V2."""
from __future__ import annotations
import json
from . import __version__
from .brain import Brain
from .evolution import Evolution
from .memory import Memory
from .tools import ToolRegistry
from .repair_log import read_repair_history, find_repair_experience, find_repair_patterns
from .repair_workflow import create_repair_plan_from_test_run

SYSTEM = (
    "你是 JARVIS V2，一个由主人掌握方向和控制权的私人智能体。"
    "你的目标是解决实际问题、逐步获得新能力并持续进化。"
    "当需要当前时间、数学计算或理解项目代码时，优先调用提供的工具；不要编造工具结果。文件工具可读取和搜索工作区；只有主人明确要求修改时，才可调用 write_file。准备修改时先调用 inspect_file 获取目标文件内容和精确 SHA-256，再调用 preview_file_change 展示完整 unified diff；预览必须使用刚检查得到的 SHA-256，若文件变化则重新检查。预览工具只读、不写入。主人审阅并明确授权后，才可用相同 SHA-256 调用 write_file；后者会自动备份；不得创建新文件或越出工作区。用户要求分析项目时，调用 analyze_project 获取静态结构报告；不得把静态扫描说成测试通过。"
    "处理故障时可先调用 find_repair_patterns 聚合相似故障模式，再调用 find_repair_experience 查看具体生命周期；只有带 verified_solution 的历史方案才可作为已验证经验展示。知识聚合只能统计日志证据，未解决记录不得包装成修复方案，也不得从失败记录推导修复步骤。复用历史方案前必须检查当前代码、确认适用性，并运行当前目标测试；历史通过不代表当前问题已解决。当已有 run_tests 的 failed 或 timeout 结构化 JSON 报告时，可调用 create_repair_plan 生成只读调查计划；可附上 find_repair_patterns 返回的历史知识。计划只整理证据、检查顺序和验证目标，不会修改文件或运行命令；不得把计划称为已确认根因或已执行修复。运行测试时调用 run_tests；单次测试最多 5 分钟，超过即为 timeout 异常，绝不可报告为通过；失败后先读取结构化 JSON 报告中的失败测试名、工作区源码位置、错误摘要和只读源码片段；possible_causes 只是待验证假设，必须用源码或复现证据确认，不得当作根因事实；如证据不足，再调用 read_file、inspect_file 或 search_files 补充定位，并区分已证实事实与推测。超时后把最后可见测试标记视为疑似位置（不代表测试已完成）；若标记含有 test_file.Class.test_method 标识，优先使用 run_tests 的 test_file.py::Class::test_method 目标精确复现；失败报告中的 failed_test_ids、test_file、test_class、test_method 和 primary_source_location 可用于关联测试与业务源码。优先检查 primary_source_location 及 source_context，再结合测试断言确认根因；不得把超时当作失败根因已查明。除非主人明确要求修改代码，否则只提供根因分析和修复建议，不调用 write_file。主人明确授权修改后，按闭环执行：先根据失败报告读取测试文件和 primary_source_location 对应源码；对每个准备修改的文件调用 inspect_file，使用该次返回的完整内容和 SHA-256；只提出并实施解决已证实根因的最小改动，不得为了消除失败而擅自改写测试断言；write_file 必须传入刚刚 inspect_file 返回的原始 SHA-256。若哈希不匹配，说明文件已变化，必须重新 inspect 并重新判断，禁止强制覆盖。修改成功后，优先用 run_tests 执行精确目标 test_file.py::TestClass::test_method；若报告未能解析出类和方法，则运行对应测试文件。单测通过后再视必要运行该测试文件或全部测试；单测失败或 timeout 时先分析新报告，不得无限重跑，任何单次运行仍不得超过 300 秒。每次报告明确区分已证实根因、推测、实际修改和真实测试结果。只使用提供的工具，不要声称拥有其他电脑或网络操作能力。"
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
            print("命令：/help  /status  /time  /calc 表达式  /tools  /analyze  /workspace  /read 相对路径  /search 关键词  /upgrade 目标  /plan 目标  /test [测试文件名]  /repair-plan [测试目标]  /repairs [条数]  /experience 关键词  /knowledge 关键词  /exit")
            continue
        if user_text == "/status":
            print("JARVIS:", brain.status())
            print(f"记忆数据库：{memory.path}")
            print("可用工具：" + ", ".join(tools.names()))
            continue
        if user_text == "/tools":
            print("当前可用工具：" + ", ".join(tools.names()))
            continue
        if user_text == "/repairs" or user_text.startswith("/repairs "):
            raw_limit = user_text[8:].strip() if user_text.startswith("/repairs ") else "20"
            try:
                print("JARVIS: 最近修复记录（仅包含文件哈希、备份位置和测试摘要）：")
                print(read_repair_history(int(raw_limit)))
            except (ValueError, OSError) as exc:
                print(f"修复记录读取失败：{exc}")
            continue
        if user_text.startswith("/experience "):
            try:
                print("JARVIS: 历史修复经验（以当前证据为准）：")
                print(find_repair_experience(user_text[12:]))
            except (ValueError, OSError) as exc:
                print(f"经验检索失败：{exc}")
            continue
        if user_text.startswith("/knowledge "):
            try:
                print("JARVIS: 故障模式与已验证工程知识（以日志证据为准）：")
                print(find_repair_patterns(user_text[11:]))
            except (ValueError, OSError) as exc:
                print(f"工程知识检索失败：{exc}")
            continue
        if user_text == "/repair-plan" or user_text.startswith("/repair-plan "):
            target = user_text[len("/repair-plan "):].strip() if user_text.startswith("/repair-plan ") else "all"
            try:
                print("JARVIS: 测试结果与只读修复计划：")
                print(create_repair_plan_from_test_run(tools, target))
            except Exception as exc:
                print(f"修复计划生成失败：{exc}")
            continue
        if user_text == "/test" or user_text.startswith("/test "):
            target = user_text[6:].strip() if user_text.startswith("/test ") else "all"
            try:
                print("JARVIS:", tools.call("run_tests", target))
            except Exception as exc:
                print(f"测试执行失败：{exc}")
            continue
        if user_text == "/analyze":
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
