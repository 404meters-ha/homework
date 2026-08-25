"""Responses 适配器：input/instructions/max_output_tokens/text.format 及响应拼接。"""
from __future__ import annotations

import httpx
import pytest

from app.adapters.responses import ResponsesAdapter, ResponsesClient
from app.errors import ErrorCode, ServiceError
from app.schemas import Message, ResponseFormat, UnifiedChatRequest
from conftest import Captured, make_transport, model_config

RESPONSES_BODY = {
    "id": "resp_1",
    "object": "response",
    "status": "completed",
    "output": [
        {"type": "reasoning", "summary": []},
        {
            "type": "message",
            "role": "assistant",
            "content": [
                {"type": "output_text", "text": "好的", "annotations": []},
                {"type": "output_text", "text": "呀"},
            ],
        },
    ],
    "usage": {"input_tokens": 9, "output_tokens": 3, "total_tokens": 12},
}


def build(handler):
    captured = Captured()
    cfg = model_config("openai-responses", base_url="https://up.example.com/v1")
    client = ResponsesClient(
        cfg.base_url, "sk-test", http=httpx.AsyncClient(transport=make_transport(handler, captured))
    )
    return ResponsesAdapter("deepseek-v4-pro", cfg, client), captured


async def test_request_assembly():
    adapter, captured = build(lambda req: httpx.Response(200, json=RESPONSES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-pro",
        messages=[
            Message(role="system", content="你是评审员"),
            Message(role="user", content="看这段代码"),
            Message(role="assistant", content="请贴出来"),
            Message(role="user", content="print(1)"),
        ],
        max_tokens=128,
    )
    resp = await adapter.chat(request, "req-1")

    assert captured.last.url.path.endswith("/responses")
    assert captured.last.headers["authorization"] == "Bearer sk-test"
    body = captured.last_body
    # system 提为顶层 instructions；assistant 保留角色；user 原样
    assert body["instructions"] == "你是评审员"
    assert body["input"] == [
        {"role": "user", "content": "看这段代码"},
        {"role": "assistant", "content": "请贴出来"},
        {"role": "user", "content": "print(1)"},
    ]
    assert body["max_output_tokens"] == 128
    assert "max_tokens" not in body

    assert resp.content == "好的呀"  # 多个 output_text 拼接，reasoning 块忽略
    assert resp.usage.input_tokens == 9
    assert resp.usage.output_tokens == 3
    assert resp.protocol == "openai-responses"


async def test_json_mode_maps_to_text_format():
    adapter, captured = build(lambda req: httpx.Response(200, json=RESPONSES_BODY))
    request = UnifiedChatRequest(
        model="deepseek-v4-pro",
        messages=[Message(role="user", content="给 JSON")],
        response_format=ResponseFormat(),
    )
    await adapter.chat(request, "req-2")
    assert captured.last_body["text"] == {"format": {"type": "json_object"}}


async def test_upstream_429_maps_to_retryable_rate_limited():
    adapter, _ = build(lambda req: httpx.Response(429, json={"error": "slow down"}))
    request = UnifiedChatRequest(model="deepseek-v4-pro", messages=[Message(role="user", content="x")])
    with pytest.raises(ServiceError) as ei:
        await adapter.chat(request, "req-3")
    assert ei.value.code == ErrorCode.ERR_UPSTREAM_RATE_LIMITED
    assert ei.value.retryable is True
