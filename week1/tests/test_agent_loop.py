"""AgentLoop 完整闭环测试（FakeLLM，不联网）。

闭环路径：用户输入 → LLM 决策 → 解析 tool_call → ToolRuntime 执行
→ ToolResult 回填 Context → 下一轮 LLM → 最终回答。
"""

import json

import pytest

from agent.loop import AgentLoop, AgentLoopError, to_openai_messages
from agent.schema import (
    EVENT_AGENT_END,
    EVENT_AGENT_START,
    EVENT_MESSAGE_END,
    EVENT_TOOL_END,
    EVENT_TOOL_START,
    AssistantMessage,
    SystemMessage,
    ToolResultMessage,
    UserMessage,
)
from agent.tools import build_default_runtime


class FakeLLM:
    """按脚本依次返回预设文本，记录每次收到的 messages。"""

    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def chat(self, messages, on_delta=None):
        self.calls.append(messages)
        text = self.replies.pop(0)
        if on_delta:
            on_delta(text)
        return text


def weather_call(city: str) -> str:
    return json.dumps(
        {"type": "tool_call", "name": "get_weather", "arguments": {"city": city}},
        ensure_ascii=False,
    )


@pytest.mark.asyncio
async def test_full_loop_with_tool_call():
    llm = FakeLLM(
        [
            f"我先查天气。{weather_call('北京')}",
            "今天北京晴，气温 11~23 度，适合出行。",
        ]
    )
    events: list[tuple[str, str]] = []
    agent = AgentLoop(
        llm=llm,
        runtime=build_default_runtime(),
        verbose=False,
        on_event=lambda name, detail: events.append((name, detail)),
    )
    answer = await agent.run("北京什么天气？")

    # 两轮 LLM：第一轮给 tool_call，第二轮给最终回答
    assert len(llm.calls) == 2
    assert answer == "今天北京晴，气温 11~23 度，适合出行。"

    # 上下文：system → user → assistant(toolCall) → toolResult → assistant(text)
    assert isinstance(agent.context[0], SystemMessage)
    assert isinstance(agent.context[1], UserMessage)
    assistant, tool_result = agent.context[2], agent.context[3]
    assert isinstance(assistant, AssistantMessage) and assistant.tool_calls
    assert isinstance(tool_result, ToolResultMessage)

    # tool_call_id 贯穿关联
    call = assistant.tool_calls[0]
    assert tool_result.result.tool_call_id == call.tool_call_id
    assert tool_result.result.name == "get_weather"
    assert tool_result.result.ok
    assert tool_result.result.data["city"] == "北京"

    # 第二轮发给 LLM 的消息里，工具结果以 tool_result JSON 回传（含 tool_call_id）
    fed_back = json.loads(llm.calls[1][-1]["content"])
    assert fed_back["type"] == "tool_result"
    assert fed_back["tool_call_id"] == call.tool_call_id
    assert fed_back["status"] == "success"

    # 关键事件按顺序出现
    names = [name for name, _ in events]
    assert names[0] == EVENT_AGENT_START
    assert names[-1] == EVENT_AGENT_END
    assert names.index(EVENT_MESSAGE_END) < names.index(EVENT_TOOL_START) < names.index(EVENT_TOOL_END)
    assert names.count(EVENT_MESSAGE_END) == 2  # 两轮各一次


@pytest.mark.asyncio
async def test_loop_with_run_python_tool():
    llm = FakeLLM(
        [
            json.dumps(
                {
                    "type": "tool_call",
                    "name": "run_python",
                    "arguments": {"code": "import datetime\ndatetime.date(2026, 9, 2).strftime('%A')"},
                }
            ),
            "2026-09-02 是星期三。",
        ]
    )
    agent = AgentLoop(llm=llm, runtime=build_default_runtime(), verbose=False)
    answer = await agent.run("2026-09-02 是星期几？")
    assert answer == "2026-09-02 是星期三。"
    result = agent.context[3].result
    assert result.ok
    assert result.data["value"] == "'Wednesday'"


@pytest.mark.asyncio
async def test_tool_error_is_fed_back_structured():
    llm = FakeLLM(
        [
            weather_call("火星"),
            "抱歉，天气库中没有火星的数据。",
        ]
    )
    agent = AgentLoop(llm=llm, runtime=build_default_runtime(), verbose=False)
    answer = await agent.run("火星天气如何？")
    assert "火星" in answer
    fed_back = json.loads(llm.calls[1][-1]["content"])
    assert fed_back["status"] == "error"
    assert fed_back["error_code"] == "CITY_NOT_FOUND"


@pytest.mark.asyncio
async def test_max_steps_guard():
    llm = FakeLLM([weather_call("北京")] * 10)
    agent = AgentLoop(
        llm=llm, runtime=build_default_runtime(), verbose=False, max_steps=2
    )
    with pytest.raises(AgentLoopError):
        await agent.run("北京天气？")
    assert len(llm.calls) == 2  # 跑满 max_steps 轮即止


def test_to_openai_messages_mapping():
    from agent.schema import TextBlock, ToolCall, ToolCallBlock

    context = [
        SystemMessage("sys"),
        UserMessage("hi"),
        AssistantMessage(
            blocks=[TextBlock("查一下"), ToolCallBlock(ToolCall(name="t", arguments={}, tool_call_id="call_x"))]
        ),
    ]
    messages = to_openai_messages(context)
    assert [m["role"] for m in messages] == ["system", "user", "assistant"]
    assert messages[2]["content"].startswith("查一下")
    replayed_call = json.loads(messages[2]["content"].splitlines()[-1])
    assert replayed_call["type"] == "tool_call"
    assert replayed_call["name"] == "t"
