"""内部消息与数据结构定义。

Agent 内部使用自定义消息结构（用户消息 / 助手消息 / 工具结果消息），
与 OpenAI 兼容协议的相互转换集中在 loop.py 的 to_openai_messages() 中。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any


def new_tool_call_id() -> str:
    """生成 tool_call_id，用于 ToolCall 与 ToolResult 的关联。"""
    return "call_" + uuid.uuid4().hex[:12]


class ToolError(Exception):
    """工具执行失败；code 会作为结构化错误码回填给模型。"""

    def __init__(self, message: str, code: str = "TOOL_ERROR"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# ToolCall / ToolResult
# ---------------------------------------------------------------------------


@dataclass
class ToolCall:
    """一次工具调用请求（由模型输出的 JSON 解析而来）。"""

    name: str
    arguments: dict[str, Any]
    tool_call_id: str = field(default_factory=new_tool_call_id)

    def to_json(self) -> str:
        """回填上下文时使用的规范化 JSON 文本（与模型约定的协议一致）。"""
        return json.dumps(
            {"type": "tool_call", "name": self.name, "arguments": self.arguments},
            ensure_ascii=False,
        )


@dataclass
class ToolResult:
    """ToolRuntime 的执行结果，通过 tool_call_id 与 ToolCall 一一关联。"""

    tool_call_id: str
    name: str
    status: str  # "success" | "error"
    data: Any = None  # 成功：业务数据；失败：错误信息
    error_code: str | None = None
    duration_ms: float | None = None  # 由 ToolRuntime 统一计时

    @property
    def ok(self) -> bool:
        return self.status == "success"

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "type": "tool_result",
            "tool_call_id": self.tool_call_id,
            "name": self.name,
            "status": self.status,
        }
        if self.ok:
            body["data"] = self.data
        else:
            body["error_code"] = self.error_code or "TOOL_ERROR"
            body["error"] = self.data
        if self.duration_ms is not None:
            body["duration_ms"] = self.duration_ms
        return body

    def to_json(self) -> str:
        return json.dumps(self.payload(), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 消息结构：助手消息由文本块 / toolCall 块组成
# ---------------------------------------------------------------------------


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolCallBlock:
    tool_call: ToolCall


Block = TextBlock | ToolCallBlock


@dataclass
class SystemMessage:
    content: str


@dataclass
class UserMessage:
    content: str


@dataclass
class AssistantMessage:
    blocks: list[Block] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.blocks if isinstance(b, TextBlock))

    @property
    def tool_calls(self) -> list[ToolCall]:
        return [b.tool_call for b in self.blocks if isinstance(b, ToolCallBlock)]


@dataclass
class ToolResultMessage:
    result: ToolResult


Message = SystemMessage | UserMessage | AssistantMessage | ToolResultMessage


# ---------------------------------------------------------------------------
# verbose 模式下的关键事件名
# ---------------------------------------------------------------------------

EVENT_AGENT_START = "agent_start"
EVENT_LOOP_STEP = "loop_step"
EVENT_ASSISTANT_STREAM = "assistant_stream"
EVENT_MESSAGE_END = "message_end"
EVENT_TOOL_START = "tool_start"
EVENT_TOOL_END = "tool_end"
EVENT_AGENT_END = "agent_end"
EVENT_AGENT_ERROR = "agent_error"
