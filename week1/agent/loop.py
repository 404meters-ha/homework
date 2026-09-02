"""AgentLoop：用户输入 → LLM 决策 → tool_call 解析 → ToolRuntime 执行
→ ToolResult 回填 Context → 下一轮 LLM → 最终回答。

工具分发逻辑全部在 ToolRuntime 内，本模块不出现按工具名的 if/else。
"""

from __future__ import annotations

import json
import time
from typing import Callable

from .llm import DeepSeekLLM
from .parser import parse_reply
from .schema import (
    EVENT_AGENT_END,
    EVENT_AGENT_ERROR,
    EVENT_AGENT_START,
    EVENT_ASSISTANT_STREAM,
    EVENT_LOOP_STEP,
    EVENT_MESSAGE_END,
    EVENT_TOOL_END,
    EVENT_TOOL_START,
    AssistantMessage,
    Message,
    SystemMessage,
    TextBlock,
    ToolCallBlock,
    ToolResultMessage,
    UserMessage,
)
from .tool_runtime import ToolRuntime
from .tools import build_default_runtime

DEFAULT_MAX_STEPS = 8


class AgentLoopError(RuntimeError):
    """Agent 循环本身的失败（如超出最大轮数）。"""


def build_system_prompt(specs: list[dict]) -> str:
    """用工具清单（仅描述 + 参数 schema）构造系统提示词。"""
    return f"""你是 DemoAgent，一个会使用工具的智能助手。

# 可用工具
{json.dumps(specs, ensure_ascii=False, indent=2)}

# 工具调用协议（必须严格遵守）
1. 需要调用工具时，只输出一个 JSON 对象，格式：
   {{"type": "tool_call", "name": "工具名", "arguments": {{...}}}}
2. arguments 必须符合该工具的 parameters schema；字符串中的换行必须转义为 \\n。
3. 输出 tool_call 后立即停止，等待结果。工具结果会以用户消息回传，形如：
   {{"type": "tool_result", "tool_call_id": "...", "name": "...", "status": "...", "data": {{...}}}}
4. 不要编造工具结果；不要臆测工具的内部实现；除上述 JSON 外不要用其他形式调用工具。
5. 信息足够后，用简体中文给出最终回答；最终回答中不要再包含 tool_call JSON。
6. 涉及"今天/现在"等时间信息时，用 run_python 工具实际计算（如 import datetime），不要凭记忆猜测。
"""


def to_openai_messages(context: list[Message]) -> list[dict]:
    """内部消息结构 → OpenAI 兼容的 chat messages。

    - AssistantMessage：文本块与 toolCall 块序列化成一条 assistant 文本；
    - ToolResultMessage：作为用户消息回传 tool_result JSON（含 tool_call_id）。
    """
    out: list[dict] = []
    for msg in context:
        if isinstance(msg, SystemMessage):
            out.append({"role": "system", "content": msg.content})
        elif isinstance(msg, UserMessage):
            out.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            out.append({"role": "assistant", "content": _assistant_content(msg)})
        elif isinstance(msg, ToolResultMessage):
            out.append({"role": "user", "content": msg.result.to_json()})
    return out


def _assistant_content(msg: AssistantMessage) -> str:
    parts = [b.text for b in msg.blocks if isinstance(b, TextBlock)]
    parts += [b.tool_call.to_json() for b in msg.blocks if isinstance(b, ToolCallBlock)]
    return "\n".join(p for p in parts if p)


class AgentLoop:
    """最小但完整的 Agent 主循环。"""

    def __init__(
        self,
        llm: DeepSeekLLM,
        runtime: ToolRuntime,
        system_prompt: str | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        verbose: bool = True,
        on_event: Callable[[str, str], None] | None = None,
    ) -> None:
        self.llm = llm
        self.runtime = runtime
        self.system_prompt = system_prompt or build_system_prompt(runtime.tool_specs())
        self.max_steps = max(1, max_steps)
        self.verbose = verbose
        self._on_event = on_event
        self.context: list[Message] = []

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def emit(self, event: str, detail: str = "") -> None:
        if self._on_event is not None:
            self._on_event(event, detail)
        if self.verbose:
            print(f"[{event}] {detail}".rstrip(), flush=True)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    async def run(self, user_input: str) -> str:
        self.context = [SystemMessage(self.system_prompt), UserMessage(user_input)]
        self.emit(EVENT_AGENT_START, f"任务: {user_input}")
        try:
            answer = await self._loop()
        except Exception as exc:
            self.emit(EVENT_AGENT_ERROR, f"{type(exc).__name__}: {exc}")
            raise
        self.emit(EVENT_AGENT_END, f"共 {len(self.context)} 条上下文消息")
        return answer

    async def _loop(self) -> str:
        for step in range(1, self.max_steps + 1):
            self.emit(EVENT_LOOP_STEP, f"第 {step}/{self.max_steps} 轮")

            text = await self.llm.chat(
                to_openai_messages(self.context),
                on_delta=self._stream_printer(),
            )
            if self.verbose:
                print(flush=True)  # 结束流式行

            parsed = parse_reply(text)
            self.context.append(
                AssistantMessage(
                    blocks=[TextBlock(parsed.visible_text)]
                    + [ToolCallBlock(c) for c in parsed.tool_calls]
                )
            )
            self.emit(
                EVENT_MESSAGE_END,
                f"输出 {len(text)} 字符, tool_call x {len(parsed.tool_calls)}",
            )

            if not parsed.tool_calls:  # 模型不再调用工具 → 最终回答
                return parsed.visible_text or text

            for call in parsed.tool_calls:
                self.emit(
                    EVENT_TOOL_START,
                    f"{call.name} arguments={json.dumps(call.arguments, ensure_ascii=False)} "
                    f"tool_call_id={call.tool_call_id}",
                )
                result = await self.runtime.execute(call)  # 唯一执行入口
                self.emit(
                    EVENT_TOOL_END,
                    f"{call.name} status={result.status} error_code={result.error_code} "
                    f"{result.duration_ms}ms",
                )
                self.context.append(ToolResultMessage(result))  # 回填上下文

        raise AgentLoopError(
            f"达到最大轮数 {self.max_steps}，模型仍在请求工具调用，已终止循环"
        )

    def _stream_printer(self) -> Callable[[str], None]:
        label_shown = False

        def on_delta(piece: str) -> None:
            nonlocal label_shown
            if self.verbose and not label_shown:
                print(f"[{EVENT_ASSISTANT_STREAM}] ", end="", flush=True)
                label_shown = True
            print(piece, end="", flush=True)  # 流式输出到终端

        return on_delta


async def agent_loop(user_input: str, verbose: bool = True) -> str:
    """一键运行默认配置的 Agent（DeepSeek + 两个示例工具）。"""
    llm = DeepSeekLLM()
    runtime = build_default_runtime()
    agent = AgentLoop(llm=llm, runtime=runtime, verbose=verbose)
    return await agent.run(user_input)
