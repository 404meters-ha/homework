"""ToolRuntime：工具注册表 + 所有工具执行的统一入口。

模型侧只能通过 tool_specs() 看到「名称 / 描述 / 参数 schema」，
handler 实现永远不会离开 Runtime；AgentLoop 中不允许出现
按工具名分发 if/else 的逻辑，一切执行都走 runtime.execute()。
"""

from __future__ import annotations

import inspect
import time
from dataclasses import dataclass
from typing import Any, Callable

from .schema import ToolCall, ToolError, ToolResult

Handler = Callable[[dict[str, Any]], Any]


@dataclass
class ToolSpec:
    """工具对模型可见的元数据（不含任何实现）。"""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRuntime:
    """通过 handlers 字典管理工具：注册、查找、执行、结构化返回。"""

    def __init__(self) -> None:
        self.handlers: dict[str, Handler] = {}
        self.specs: dict[str, ToolSpec] = {}

    # ------------------------------------------------------------------
    # 注册与查询
    # ------------------------------------------------------------------

    def register(self, spec: ToolSpec, handler: Handler) -> None:
        if spec.name in self.handlers:
            raise ValueError(f"工具重复注册: {spec.name}")
        self.handlers[spec.name] = handler
        self.specs[spec.name] = spec

    def tool_specs(self) -> list[dict[str, Any]]:
        """暴露给模型的工具清单：只有描述与参数 schema，没有 handler。"""
        return [self.specs[name].to_prompt_dict() for name in sorted(self.specs)]

    def has(self, name: str) -> bool:
        return name in self.handlers

    # ------------------------------------------------------------------
    # 统一执行入口
    # ------------------------------------------------------------------

    async def execute(self, call: ToolCall) -> ToolResult:
        """按名称查找 handler 并执行，任何失败都收敛为结构化 ToolResult。"""
        started = time.perf_counter()
        result = await self._execute(call)
        result.duration_ms = round((time.perf_counter() - started) * 1000, 1)
        return result

    async def _execute(self, call: ToolCall) -> ToolResult:
        def _error(code: str, message: str) -> ToolResult:
            return ToolResult(
                tool_call_id=call.tool_call_id,
                name=call.name,
                status="error",
                data=message,
                error_code=code,
            )

        handler = self.handlers.get(call.name)
        if handler is None:
            return _error(
                "UNKNOWN_TOOL",
                f"未知工具: {call.name!r}（可用: {', '.join(sorted(self.handlers)) or '无'}）",
            )

        if not isinstance(call.arguments, dict):
            return _error("INVALID_ARGUMENTS", "arguments 必须是 JSON 对象")

        missing = self._missing_required(call.name, call.arguments)
        if missing:
            return _error(
                "INVALID_ARGUMENTS", f"缺少必填参数: {', '.join(missing)}"
            )

        try:
            outcome = handler(dict(call.arguments))
            if inspect.isawaitable(outcome):
                outcome = await outcome
        except ToolError as exc:
            return _error(exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 - 失败也要结构化回填给模型
            return _error("EXECUTION_ERROR", f"{type(exc).__name__}: {exc}")

        if not isinstance(outcome, dict):
            outcome = {"result": outcome}
        return ToolResult(
            tool_call_id=call.tool_call_id,
            name=call.name,
            status="success",
            data=outcome,
        )

    def _missing_required(self, name: str, arguments: dict[str, Any]) -> list[str]:
        spec = self.specs.get(name)
        if spec is None:
            return []
        required = spec.parameters.get("required", []) if isinstance(spec.parameters, dict) else []
        return [key for key in required if key not in arguments]
