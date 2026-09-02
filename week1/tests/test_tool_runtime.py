"""ToolRuntime：注册、统一执行入口、结构化错误。"""

import json

import pytest

from agent.schema import ToolCall, ToolError
from agent.tool_runtime import ToolRuntime, ToolSpec


def make_runtime():
    runtime = ToolRuntime()

    def echo(args):
        return {"echo": args["text"]}

    async def async_double(args):
        return {"value": args["x"] * 2}

    runtime.register(
        ToolSpec(name="echo", description="回显文本",
                 parameters={"type": "object", "properties": {"text": {"type": "string"}},
                             "required": ["text"]}),
        echo,
    )
    runtime.register(
        ToolSpec(name="async_double", description="异步翻倍",
                 parameters={"type": "object", "properties": {"x": {"type": "number"}},
                             "required": ["x"]}),
        async_double,
    )
    return runtime


@pytest.mark.asyncio
async def test_execute_success_keeps_tool_call_id():
    runtime = make_runtime()
    call = ToolCall(name="echo", arguments={"text": "hi"}, tool_call_id="call_abc")
    result = await runtime.execute(call)
    assert result.ok
    assert result.tool_call_id == "call_abc"
    assert result.data == {"echo": "hi"}
    assert result.duration_ms is not None


@pytest.mark.asyncio
async def test_async_handler_supported():
    runtime = make_runtime()
    result = await runtime.execute(ToolCall(name="async_double", arguments={"x": 4}))
    assert result.data == {"value": 8}


@pytest.mark.asyncio
async def test_unknown_tool():
    runtime = make_runtime()
    result = await runtime.execute(ToolCall(name="nope", arguments={}))
    assert not result.ok
    assert result.error_code == "UNKNOWN_TOOL"


@pytest.mark.asyncio
async def test_missing_required_argument():
    runtime = make_runtime()
    result = await runtime.execute(ToolCall(name="echo", arguments={}))
    assert result.error_code == "INVALID_ARGUMENTS"
    assert "text" in result.data


@pytest.mark.asyncio
async def test_tool_error_maps_code():
    runtime = ToolRuntime()
    runtime.register(
        ToolSpec(name="boom", description="", parameters={"type": "object", "properties": {}}),
        lambda args: (_ for _ in ()).throw(ToolError("炸了", "BOOM_CODE")),
    )
    result = await runtime.execute(ToolCall(name="boom", arguments={}))
    assert result.status == "error"
    assert result.error_code == "BOOM_CODE"


@pytest.mark.asyncio
async def test_generic_exception_maps_to_execution_error():
    runtime = ToolRuntime()
    runtime.register(
        ToolSpec(name="crash", description="", parameters={"type": "object", "properties": {}}),
        lambda args: 1 / 0,
    )
    result = await runtime.execute(ToolCall(name="crash", arguments={}))
    assert result.error_code == "EXECUTION_ERROR"
    assert "ZeroDivisionError" in result.data


def test_tool_specs_do_not_leak_handlers():
    runtime = make_runtime()
    specs = runtime.tool_specs()
    assert [s["name"] for s in specs] == ["async_double", "echo"]
    for spec in specs:
        assert set(spec) == {"name", "description", "parameters"}
    dumped = json.dumps(specs)
    assert "handler" not in dumped
    assert "args" not in dumped  # handler 函数体不可见
