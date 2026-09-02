"""Messages（Anthropic）适配器：头/system 顶层/max_tokens 必填/cache 用量/JSON 注入。"""
from __future__ import annotations

import httpx
import pytest

from app.adapters.messages import JSON_INSTRUCTION, MessagesAdapter, MessagesClient
from app.schemas import Message, ResponseFormat, UnifiedChatRequest
from conftest import Captured, make_transport, model_config

MESSAGES_BODY = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "content": [{"type": "text", "text": "收到"}, {"type": "text", "text": "！"}],
    "stop_reason": "end_turn",
    "usage": {
        "input_tokens": 12,
        "output_tokens": 5,
        "cache_read_input_tokens": 4,
        "cache_creation_input_tokens": 2,
    },
}


def build(handler):
    captured = Captured()
    cfg = model_config("anthropic-messages", base_url="https://up.example.com")
    client = MessagesClient(
        cfg.base_url, "sk-ant-test", http=httpx.AsyncClient(transport=make_transport(handler, captured))
    )
    return MessagesAdapter("deepseek-v4-flash-vision-exp", cfg, client), captured


async def test_request_assembly_and_headers():
    adapter, captured = build(lambda req: httpx.Response(200, json=MESSAGES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-flash-vision-exp",
        messages=[Message(role="system", content="你是翻译"), Message(role="user", content="hi")],
    )
    resp = await adapter.chat(request, "req-1")

    assert captured.last.url.path.endswith("/messages")
    headers = captured.last.headers
    assert headers["x-api-key"] == "sk-ant-test"  # 与 OpenAI 系的 Bearer 完全不同
    assert headers["anthropic-version"] == "2023-06-01"
    body = captured.last_body
    assert body["system"] == "你是翻译"  # system 是顶层字段
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["max_tokens"] == 512  # 协议必填，统一层缺省取配置
    assert "instructions" not in body and "input" not in body

    assert resp.content == "收到！"
    assert resp.usage.input_tokens == 12
    assert resp.usage.output_tokens == 5
    assert resp.usage.cache_read_tokens == 4
    assert resp.usage.cache_write_tokens == 2
    assert resp.protocol == "anthropic-messages"


async def test_json_mode_injects_system_instruction():
    adapter, captured = build(lambda req: httpx.Response(200, json=MESSAGES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-flash-vision-exp",
        messages=[Message(role="user", content="给 JSON")],
        response_format=ResponseFormat(),
    )
    await adapter.chat(request, "req-2")
    assert JSON_INSTRUCTION in captured.last_body["system"]
    assert "response_format" not in captured.last_body  # 该协议无此原生字段


async def test_json_mode_appends_to_existing_system():
    adapter, captured = build(lambda req: httpx.Response(200, json=MESSAGES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-flash-vision-exp",
        messages=[Message(role="system", content="你是数据抽取器"), Message(role="user", content="抽字段")],
        response_format=ResponseFormat(),
    )
    await adapter.chat(request, "req-3")
    system = captured.last_body["system"]
    assert system.startswith("你是数据抽取器")
    assert JSON_INSTRUCTION in system


async def test_max_tokens_explicit_overrides_default():
    adapter, captured = build(lambda req: httpx.Response(200, json=MESSAGES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-flash-vision-exp", messages=[Message(role="user", content="x")], max_tokens=77
    )
    await adapter.chat(request, "req-4")
    assert captured.last_body["max_tokens"] == 77
