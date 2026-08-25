"""Chat Completions 适配器：请求组装 / 响应转换 / 错误映射（architecture §5.1、§5.2）。"""
from __future__ import annotations

import httpx
import pytest

from app.adapters.chat_completions import ChatCompletionsAdapter, ChatCompletionsClient
from app.errors import ErrorCode, ServiceError
from app.schemas import Message, ResponseFormat, UnifiedChatRequest
from conftest import Captured, make_transport, model_config

CC_RESPONSE = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "你好，世界"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
}


def build(handler):
    captured = Captured()
    cfg = model_config("openai-chat-completions")
    client = ChatCompletionsClient(
        cfg.base_url, "sk-test", http=httpx.AsyncClient(transport=make_transport(handler, captured))
    )
    return ChatCompletionsAdapter("deepseek-chat", cfg, client), captured


async def test_request_assembly_and_response_conversion():
    adapter, captured = build(lambda req: httpx.Response(200, json=CC_RESPONSE))
    request = UnifiedChatRequest(
        model="deepseek-chat",
        messages=[Message(role="system", content="你是助手"), Message(role="user", content="打个招呼")],
        max_tokens=256,
        temperature=0.2,
    )
    resp = await adapter.chat(request, "req-1")

    assert captured.last.url.path.endswith("/chat/completions")
    assert captured.last.headers["authorization"] == "Bearer sk-test"
    body = captured.last_body
    assert body["model"] == "deepseek-chat"
    assert body["messages"] == [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "打个招呼"},
    ]
    assert body["max_tokens"] == 256
    assert body["temperature"] == 0.2
    assert "stream" not in body  # 非流式不带 stream 键

    assert resp.id == "req-1"
    assert resp.model == "deepseek-chat"
    assert resp.protocol == "openai-chat-completions"
    assert resp.content == "你好，世界"
    assert resp.usage.input_tokens == 11
    assert resp.usage.output_tokens == 7
    assert resp.usage.cache_read_tokens == 0  # 该协议无 cache 分类


async def test_max_tokens_falls_back_to_config_default():
    adapter, captured = build(lambda req: httpx.Response(200, json=CC_RESPONSE))
    request = UnifiedChatRequest(model="deepseek-chat", messages=[Message(role="user", content="hi")])
    await adapter.chat(request, "req-2")
    assert captured.last_body["max_tokens"] == 512  # model_config 里 default_max_tokens=512


async def test_json_mode_uses_native_response_format():
    adapter, captured = build(lambda req: httpx.Response(200, json=CC_RESPONSE))
    request = UnifiedChatRequest(
        model="deepseek-chat",
        messages=[Message(role="user", content="给个 JSON")],
        response_format=ResponseFormat(),
    )
    await adapter.chat(request, "req-3")
    assert captured.last_body["response_format"] == {"type": "json_object"}


async def test_upstream_401_maps_to_auth_error_not_retryable():
    adapter, _ = build(lambda req: httpx.Response(401, json={"error": "bad key"}))
    request = UnifiedChatRequest(model="deepseek-chat", messages=[Message(role="user", content="x")])
    with pytest.raises(ServiceError) as ei:
        await adapter.chat(request, "req-4")
    assert ei.value.code == ErrorCode.ERR_UPSTREAM_AUTH
    assert ei.value.retryable is False
    assert ei.value.details["upstream_status"] == 401


async def test_upstream_500_maps_to_retryable_server_error():
    adapter, _ = build(lambda req: httpx.Response(500, text="boom"))
    request = UnifiedChatRequest(model="deepseek-chat", messages=[Message(role="user", content="x")])
    with pytest.raises(ServiceError) as ei:
        await adapter.chat(request, "req-5")
    assert ei.value.code == ErrorCode.ERR_UPSTREAM_SERVER
    assert ei.value.retryable is True
