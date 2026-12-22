"""Small, explicit tool registry: only registered functions are callable."""
from __future__ import annotations

import ast
import operator
from datetime import datetime


_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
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
        self._tools = {"time": self.current_time, "calc": self.calculate}

    def names(self) -> list[str]:
        return sorted(self._tools)

    def call(self, name: str, argument: str = "") -> str:
        if name not in self._tools:
            raise KeyError(f"未授权或不存在的工具：{name}")
        return str(self._tools[name](argument))

    @staticmethod
    def current_time(_: str = "") -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")

    @staticmethod
    def calculate(expression: str) -> str:
        tree = ast.parse(expression, mode="eval")
        result = _calculate_node(tree)
        if isinstance(result, (int, float)) and abs(result) > 10**15:
            raise ValueError("计算结果超出安全范围")
        return str(result)
