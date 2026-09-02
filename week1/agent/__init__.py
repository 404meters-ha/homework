"""week1：基于 DeepSeek API 的最小 Agent Loop + Tool Runtime 演示包。"""

from .llm import DeepSeekLLM, LLMConfigError
from .loop import AgentLoop, AgentLoopError, agent_loop, build_system_prompt, to_openai_messages
from .parser import ParsedReply, parse_reply
from .sandbox_runner import SandboxError, SandboxOutcome, run_code
from .schema import (
    AssistantMessage,
    SystemMessage,
    TextBlock,
    ToolCall,
    ToolCallBlock,
    ToolError,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from .tool_runtime import ToolRuntime, ToolSpec
from .tools import build_default_runtime

__all__ = [
    "AgentLoop",
    "AgentLoopError",
    "AssistantMessage",
    "DeepSeekLLM",
    "LLMConfigError",
    "ParsedReply",
    "SandboxError",
    "SandboxOutcome",
    "SystemMessage",
    "TextBlock",
    "ToolCall",
    "ToolCallBlock",
    "ToolError",
    "ToolResult",
    "ToolResultMessage",
    "ToolRuntime",
    "ToolSpec",
    "UserMessage",
    "agent_loop",
    "build_default_runtime",
    "build_system_prompt",
    "parse_reply",
    "run_code",
    "to_openai_messages",
]
