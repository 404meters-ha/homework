"""编排器：重试语义 / 结构化校验 / 限流与记录 / 模板渲染 / 流式 SSE（PRD FR-2/3/4/6）。"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.adapters import AdapterRegistry
from app.adapters.chat_completions import ChatCompletionsAdapter, ChatCompletionsClient
from app.config import AppConfig, RateLimitConfig, RetryConfig
from app.core.orchestrator import Orchestrator
from app.core.ratelimit import SlidingWindowLimiter
from app.core.templates import TemplateStore
from app.errors import ErrorCode, ServiceError
from app.observability.recorder import CallRecorder
from app.schemas import Message, PromptRef, ResponseFormat, UnifiedChatRequest
from conftest import Captured, make_transport, model_config, sse_body

OK_BODY = {
    "id": "chatcmpl-1",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"a": 1}'}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
}


def ok_response(content: str = '{"a": 1}') -> httpx.Response:
    return httpx.Response(200, json={**OK_BODY, "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})


def build_orchestrator(handler, tmp_path: Path, *, rate_limit: RateLimitConfig | None = None, retry: RetryConfig | None = None):
    cfg = model_config("openai-chat-completions")
    config = AppConfig(
        models={"deepseek-chat": cfg},
        retry=retry or RetryConfig(max_retries=3, base_delay_ms=5, jitter=0),
    )
    captured = Captured()
    client = ChatCompletionsClient(cfg.base_url, "sk-test", http=httpx.AsyncClient(transport=make_transport(handler, captured)))
    registry = AdapterRegistry()
    registry.register("deepseek-chat", ChatCompletionsAdapter("deepseek-chat", cfg, client))
    templates = TemplateStore(tmp_path / "templates")
    limiter = SlidingWindowLimiter()
    limiter.register("deepseek-chat", rate_limit or RateLimitConfig(limit=1000, window_seconds=60))
    recorder = CallRecorder()
    orchestrator = Orchestrator(registry, templates, limiter, recorder, config)
    return orchestrator, recorder, captured


def plain_request(**kw) -> UnifiedChatRequest:
    base = {"model": "deepseek-chat", "messages": [Message(role="user", content="hi")]}
    base.update(kw)
    return UnifiedChatRequest(**base)


# ---------------- 重试（PRD AC6.2） ----------------

async def test_retry_succeeds_after_500(tmp_path):
    state = {"count": 0}

    def handler(request):
        state["count"] += 1
        if state["count"] == 1:
            return httpx.Response(500, text="boom")
        return ok_response()

    orchestrator, _, captured = build_orchestrator(handler, tmp_path)
    prep = await orchestrator.prepare(plain_request(), "req-r1")
    resp = await orchestrator.execute(prep)

    assert resp.content == '{"a": 1}'
    assert resp.timing.retries == 1
    assert len(captured.requests) == 2  # 初次 + 1 次重试


async def test_retry_exhausted_after_max_3_retries(tmp_path):
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        return httpx.Response(500, text="always down")

    orchestrator, recorder, captured = build_orchestrator(handler, tmp_path)
    prep = await orchestrator.prepare(plain_request(), "req-r2")
    with pytest.raises(ServiceError) as ei:
        await orchestrator.execute(prep)

    assert ei.value.code == ErrorCode.ERR_UPSTREAM_SERVER
    assert calls["count"] == 4  # 初次 + 最多 3 次重试
    records = recorder.snapshot()
    assert records[-1].status == "error"
    assert records[-1].timing.retries == 3
    assert records[-1].error_code == "ERR_UPSTREAM_SERVER"


async def test_401_not_retried(tmp_path):
    calls = {"count": 0}

    def handler(request):
        calls["count"] += 1
        return httpx.Response(401, text="no key")

    orchestrator, _, _ = build_orchestrator(handler, tmp_path)
    prep = await orchestrator.prepare(plain_request(), "req-r3")
    with pytest.raises(ServiceError) as ei:
        await orchestrator.execute(prep)
    assert ei.value.code == ErrorCode.ERR_UPSTREAM_AUTH
    assert calls["count"] == 1


async def test_retry_backoff_doubles(tmp_path):
    """jitter=0 时退避序列应为 base × 1, 2, 4（architecture §6.1）。"""
    from app.core.retry import RetryPolicy

    policy = RetryPolicy(max_retries=3, base_delay_ms=1000, jitter=0)
    assert [round(policy.delay_seconds(i) * 1000) for i in range(3)] == [1000, 2000, 4000]


# ---------------- 结构化输出（PRD AC3.1/3.2） ----------------

async def test_structured_valid_json_passes(tmp_path):
    orchestrator, _, _ = build_orchestrator(lambda r: ok_response('{"name": "Tom", "age": 3}'), tmp_path)
    prep = await orchestrator.prepare(plain_request(response_format=ResponseFormat()), "req-j1")
    resp = await orchestrator.execute(prep)
    assert json.loads(resp.content) == {"name": "Tom", "age": 3}


async def test_structured_invalid_json_rejected(tmp_path):
    orchestrator, recorder, _ = build_orchestrator(lambda r: ok_response("这不是 JSON"), tmp_path)
    prep = await orchestrator.prepare(plain_request(response_format=ResponseFormat()), "req-j2")
    with pytest.raises(ServiceError) as ei:
        await orchestrator.execute(prep)
    assert ei.value.code == ErrorCode.ERR_INVALID_JSON
    assert "这不是 JSON" in ei.value.details["raw_prefix"]
    assert recorder.snapshot()[-1].error_code == "ERR_INVALID_JSON"


# ---------------- 路由 / 限流 / 记录（PRD AC1.2、AC5.3、AC6.1） ----------------

async def test_model_not_found_returns_404_and_records(tmp_path):
    orchestrator, recorder, _ = build_orchestrator(lambda r: ok_response(), tmp_path)
    with pytest.raises(ServiceError) as ei:
        await orchestrator.prepare(UnifiedChatRequest(model="no-such", messages=[Message(role="user", content="x")]), "req-m1")
    assert ei.value.code == ErrorCode.ERR_MODEL_NOT_FOUND
    assert ei.value.http_status == 404
    assert recorder.snapshot()[-1].error_code == "ERR_MODEL_NOT_FOUND"


async def test_rate_limit_429_without_touching_upstream(tmp_path):
    orchestrator, recorder, captured = build_orchestrator(
        lambda r: ok_response(), tmp_path, rate_limit=RateLimitConfig(limit=1, window_seconds=60)
    )
    first = await orchestrator.prepare(plain_request(), "req-l1")
    assert (await orchestrator.execute(first)).content  # 第一次通过

    with pytest.raises(ServiceError) as ei:
        await orchestrator.prepare(plain_request(), "req-l2")
    assert ei.value.code == ErrorCode.ERR_RATE_LIMITED
    assert ei.value.http_status == 429
    assert len(captured.requests) == 1  # 限流后未触达上游
    record = recorder.snapshot()[-1]
    assert record.status == "rate_limited"
    assert record.error_code == "ERR_RATE_LIMITED"


# ---------------- 模板渲染（PRD FR-4） ----------------

async def test_prompt_ref_rendered_into_messages(tmp_path):
    orchestrator, _, captured = build_orchestrator(lambda r: ok_response(), tmp_path)
    orchestrator._templates.create_version("greeter", "1.0.0", "用{{lang}}说你好", ["lang"])
    request = UnifiedChatRequest(
        model="deepseek-chat",
        prompt_ref=PromptRef(name="greeter", version="1.0.0", variables={"lang": "法语"}),
    )
    prep = await orchestrator.prepare(request, "req-t1")
    assert prep.request.messages == [Message(role="user", content="用法语说你好")]
    await orchestrator.execute(prep)
    assert captured.last_body["messages"] == [{"role": "user", "content": "用法语说你好"}]


async def test_messages_and_prompt_ref_mutually_exclusive():
    with pytest.raises(ValueError):  # pydantic 校验拒绝
        UnifiedChatRequest(
            model="deepseek-chat",
            messages=[Message(role="user", content="x")],
            prompt_ref=PromptRef(name="greeter", variables={}),
        )


# ---------------- 流式（PRD FR-2 / AC2.1-2.3） ----------------

def parse_sse(lines: list[str]) -> list[dict]:
    events = []
    for line in lines:
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


async def collect_stream(orchestrator, prep) -> list[str]:
    return [chunk async for chunk in orchestrator.stream_events(prep)]


async def test_stream_emits_chunks_then_done(tmp_path):
    stream = sse_body(
        {"choices": [{"index": 0, "delta": {"content": "哈"}}]},
        {"choices": [{"index": 0, "delta": {"content": "喽"}}]},
        {"choices": [{"index": 0, "delta": {}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
        done=True,
    )
    orchestrator, recorder, _ = build_orchestrator(lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream), tmp_path)
    prep = await orchestrator.prepare(plain_request(stream=True), "req-s1")
    events = parse_sse(await collect_stream(orchestrator, prep))

    types = [e["type"] for e in events]
    assert types[0] == "chunk" and types[-1] == "done"
    assert "".join(e["delta"] for e in events if e["type"] == "chunk") == "哈喽"
    done = events[-1]
    assert done["usage"]["input_tokens"] == 3
    assert done["timing"]["first_token_ms"] is not None
    assert recorder.snapshot()[-1].status == "ok"


async def test_stream_retry_before_first_chunk(tmp_path):
    state = {"count": 0}

    def handler(request):
        state["count"] += 1
        if state["count"] == 1:
            return httpx.Response(500, text="first fails")
        stream = sse_body(
            {"choices": [{"index": 0, "delta": {"content": "好"}}]},
            {"choices": [{"index": 0, "delta": {}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}},
            done=True,
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)

    orchestrator, _, captured = build_orchestrator(handler, tmp_path)
    prep = await orchestrator.prepare(plain_request(stream=True), "req-s2")
    events = parse_sse(await collect_stream(orchestrator, prep))

    assert state["count"] == 2  # 首 chunk 前失败可整体重试
    assert events[-1]["type"] == "done"
    assert events[-1]["timing"]["retries"] == 1


async def test_stream_structured_buffers_and_validates(tmp_path):
    """结构化 + 流式：缓冲后校验，非法 JSON 以 error 事件收尾（不吐坏 JSON）。"""
    stream = sse_body(
        {"choices": [{"index": 0, "delta": {"content": "这不是"}}]},
        {"choices": [{"index": 0, "delta": {"content": "JSON"}}]},
        {"choices": [{"index": 0, "delta": {}}], "usage": {"prompt_tokens": 2, "completion_tokens": 2}},
        done=True,
    )
    orchestrator, recorder, _ = build_orchestrator(lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream), tmp_path)
    prep = await orchestrator.prepare(plain_request(stream=True, response_format=ResponseFormat()), "req-s3")
    events = parse_sse(await collect_stream(orchestrator, prep))

    assert [e["type"] for e in events] == ["error"]
    assert events[0]["error"]["code"] == "ERR_INVALID_JSON"
    assert recorder.snapshot()[-1].error_code == "ERR_INVALID_JSON"
