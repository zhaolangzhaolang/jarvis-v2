"""Small, explicit tool registry callable by the model."""
from __future__ import annotations
import ast, operator
from datetime import datetime
from .workspace import describe_workspace, read_workspace_file, search_workspace
from .project_analysis import analyze_project

_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
           ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}

def _calculate_node(node):
    if isinstance(node, ast.Expression):
        return _calculate_node(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        left, right = _calculate_node(node.left), _calculate_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 8:
            raise ValueError("指数过大")
        return _BINOPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_calculate_node(node.operand))
    raise ValueError("只支持数字及 + - * / // % ** 和括号")

class ToolRegistry:
    def __init__(self) -> None:
        self._tools = {"time": self.current_time, "calc": self.calculate, "workspace": self.describe_workspace, "read_file": self.read_file, "search_files": self.search_files, "analyze_project": self.analyze_project}

    @staticmethod
    def analyze_project(_: str = "") -> str:
        return analyze_project()

    @staticmethod
    def describe_workspace(_: str = "") -> str:
        return describe_workspace()

    @staticmethod
    def read_file(path: str) -> str:
        return read_workspace_file(path)

    @staticmethod
    def search_files(keyword: str) -> str:
        return search_workspace(keyword)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def call(self, name: str, argument: str = "") -> str:
        if name not in self._tools:
            raise KeyError(f"未授权或不存在的工具：{name}")
        return str(self._tools[name](argument))

    def model_tool_specs(self) -> list[dict]:
        return [
            {"type": "function", "function": {
                "name": "time", "description": "获取当前本地时间",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
            {"type": "function", "function": {
                "name": "calc", "description": "计算简单数学表达式",
                "parameters": {"type": "object", "properties": {
                    "expression": {"type": "string", "description": "例如 12 * (3 + 4)"}},
                    "required": ["expression"], "additionalProperties": False}}},
            {"type": "function", "function": {
                "name": "analyze_project", "description": "扫描当前项目的 Python 模块、类函数、导入关系、语法问题和待办标记；不执行代码",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
            {"type": "function", "function": {
                "name": "workspace", "description": "查看当前项目工作区的目录概览",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
            {"type": "function", "function": {
                "name": "read_file", "description": "只读查看工作区中的 UTF-8 项目文件",
                "parameters": {"type": "object", "properties": {
                    "path": {"type": "string", "description": "相对工作区路径，例如 src/jarvis_v2/app.py"}},
                    "required": ["path"], "additionalProperties": False}}},
            {"type": "function", "function": {
                "name": "search_files", "description": "在工作区文本文件中搜索关键词",
                "parameters": {"type": "object", "properties": {
                    "keyword": {"type": "string", "description": "至少两个字符的搜索词"}},
                    "required": ["keyword"], "additionalProperties": False}}},
        ]

    def call_from_model(self, name: str, arguments: dict) -> str:
        if name == "time":
            return self.call("time")
        if name == "calc":
            expression = arguments.get("expression")
            if not isinstance(expression, str):
                raise ValueError("calc 参数 expression 必须是文本")
            return self.call("calc", expression)
        if name == "analyze_project":
            return self.call("analyze_project")
        if name == "workspace":
            return self.call("workspace")
        if name == "read_file":
            path = arguments.get("path")
            if not isinstance(path, str):
                raise ValueError("read_file 参数 path 必须是文本")
            return self.call("read_file", path)
        if name == "search_files":
            keyword = arguments.get("keyword")
            if not isinstance(keyword, str):
                raise ValueError("search_files 参数 keyword 必须是文本")
            return self.call("search_files", keyword)
        raise KeyError(f"未授权或不存在的工具：{name}")

    @staticmethod
    def current_time(_: str = "") -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")

    @staticmethod
    def calculate(expression: str) -> str:
        result = _calculate_node(ast.parse(expression, mode="eval"))
        if isinstance(result, (int, float)) and abs(result) > 10**15:
            raise ValueError("计算结果超出安全范围")
        return str(result)
