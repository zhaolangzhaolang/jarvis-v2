"""Interactive first-run experience for JARVIS V2."""
from __future__ import annotations

from . import __version__
from .brain import Brain
from .evolution import Evolution
from .memory import Memory
from .tools import ToolRegistry


SYSTEM = (
    "你是 JARVIS V2，一个由主人掌握方向和控制权的私人智能体。"
    "你的目标是解决实际问题、逐步获得新能力并持续进化。"
    "诚实说明能力边界；未经明确授权，不得声称或执行外部操作、修改代码、"
    "部署升级、访问私人数据或产生费用。工具权限由 Core 控制。"
)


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
            print("命令：/help  /status  /time  /calc 表达式  /tools  /upgrade 目标  /exit")
            continue
        if user_text == "/status":
            print("JARVIS:", brain.status())
            print(f"记忆数据库：{memory.path}")
            print("可用工具：" + ", ".join(tools.names()))
            continue
        if user_text == "/tools":
            print("当前可用工具：" + ", ".join(tools.names()))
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
        if user_text.startswith("/upgrade "):
            try:
                path = evolution.propose(user_text[9:])
                print(f"JARVIS: 已生成待审阅升级提案：{path}")
            except Exception as exc:
                print(f"提案生成失败：{exc}")
            continue

        memory.add("user", user_text)
        messages = [{"role": "system", "content": SYSTEM}, *memory.recent(20)]
        try:
            answer = brain.reply(messages)
        except RuntimeError as exc:
            answer = str(exc)
        print("JARVIS:", answer)
        memory.add("assistant", answer)


if __name__ == "__main__":
    main()
