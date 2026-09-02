"""三协议流式事件翻译（architecture §5.3）：原生 SSE → 统一 chunk/done。"""
from __future__ import annotations

import httpx

from app.adapters.chat_completions import ChatCompletionsAdapter, ChatCompletionsClient
from app.adapters.messages import MessagesAdapter, MessagesClient
from app.adapters.responses import ResponsesAdapter, ResponsesClient
from app.schemas import Message, UnifiedChatRequest
from conftest import anthropic_sse, make_transport, model_config, sse_body
from conftest import Captured


def sse_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def request_for(model: str) -> UnifiedChatRequest:
    return UnifiedChatRequest(model=model, messages=[Message(role="user", content="hi")], stream=True)


async def test_chat_completions_stream_translation():
    captured = Captured()
    cfg = model_config("openai-chat-completions")
    stream = sse_body(
        {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"choices": [{"index": 0, "delta": {"content": "你"}}]},
        {"choices": [{"index": 0, "delta": {"content": "好"}}]},
        {"choices": [{"index": 0, "delta": {}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
        done=True,
    )
    adapter = ChatCompletionsAdapter(
        "chat-model", cfg,
        ChatCompletionsClient(cfg.base_url, "sk-test", http=httpx.AsyncClient(transport=make_transport(lambda r: sse_response(stream), captured))),
    )
    events = [e async for e in adapter.chat_stream(request_for("chat-model"), "req-s1")]

    assert captured.last_body["stream"] is True
    assert captured.last_body["stream_options"] == {"include_usage": True}
    chunks = [e for e in events if e.type == "chunk"]
    assert [c.delta for c in chunks] == ["你", "好"]  # 首 chunk 的空 content 被丢弃
    done = events[-1]
    assert done.type == "done"
    assert done.usage.input_tokens == 5 and done.usage.output_tokens == 2


async def test_responses_stream_translation():
    captured = Captured()
    cfg = model_config("openai-responses")
    stream = sse_body(
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.in_progress"},
        {"type": "response.output_text.delta", "delta": "早"},
        {"type": "response.output_text.delta", "delta": "上好"},
        {"type": "response.output_text.done", "text": "早上好"},
        {"type": "response.completed", "response": {"id": "resp_1", "usage": {"input_tokens": 6, "output_tokens": 3}}},
    )
    adapter = ResponsesAdapter(
        "deepseek-v4-pro", cfg,
        ResponsesClient(cfg.base_url, "sk-test", http=httpx.AsyncClient(transport=make_transport(lambda r: sse_response(stream), captured))),
    )
    events = [e async for e in adapter.chat_stream(request_for("deepseek-v4-pro"), "req-s2")]

    assert captured.last_body["stream"] is True
    chunks = [e for e in events if e.type == "chunk"]
    assert [c.delta for c in chunks] == ["早", "上好"]  # 非 delta 事件全部忽略
    done = events[-1]
    assert done.type == "done"
    assert done.usage.input_tokens == 6 and done.usage.output_tokens == 3


async def test_messages_stream_translation_merges_two_segment_usage():
    captured = Captured()
    cfg = model_config("anthropic-messages", base_url="https://up.example.com")
    stream = anthropic_sse(
        ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 12, "cache_read_input_tokens": 4, "cache_creation_input_tokens": 2, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "晚"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "安"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"}),
    )
    adapter = MessagesAdapter(
        "deepseek-v4-flash-vision-exp", cfg,
        MessagesClient(cfg.base_url, "sk-ant", http=httpx.AsyncClient(transport=make_transport(lambda r: sse_response(stream), captured))),
    )
    events = [e async for e in adapter.chat_stream(request_for("deepseek-v4-flash-vision-exp"), "req-s3")]

    chunks = [e for e in events if e.type == "chunk"]
    assert [c.delta for c in chunks] == ["晚", "安"]
    done = events[-1]
    assert done.type == "done"
    # usage 两段合并：input/cache 来自 message_start，output 来自 message_delta
    assert done.usage.input_tokens == 12
    assert done.usage.output_tokens == 2
    assert done.usage.cache_read_tokens == 4
    assert done.usage.cache_write_tokens == 2
