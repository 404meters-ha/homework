"""/api/v1/chat 编排（architecture §6）：模板解析 → 限流 → 重试 → 适配器 → 结构化校验 → 记录。

- prepare()：同步前置检查，失败抛 ServiceError（404/422/429，正常 JSON 错误体）；
- execute()：非流式执行；
- stream_events()：流式执行（产出 SSE 文本行）。

重试语义（PRD FR-6）：仅可重试错误；最多重试 3 次；流式只在首个 chunk 产出前允许整请求重试。
结构化语义（PRD FR-3）：response_format 请求出口强校验；流式场景为保证约束改为缓冲后校验
（上游仍收到协议侧约束参数）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from ..adapters import AdapterRegistry
from ..adapters.base import ModelAdapter
from ..config import AppConfig
from ..errors import ErrorCode, ServiceError
from ..observability.recorder import CallRecorder
from ..schemas import (
    ErrorBody,
    Timing,
    UnifiedChatRequest,
    UnifiedChatResponse,
    UnifiedSSEEvent,
    Usage,
)
from .ratelimit import SlidingWindowLimiter
from .retry import RetryPolicy
from .templates import TemplateStore

logger = logging.getLogger("week1.calls")


@dataclass
class PreparedCall:
    request_id: str
    request: UnifiedChatRequest  # messages 已解析（prompt_ref 已渲染）
    adapter: ModelAdapter


class Orchestrator:
    def __init__(
        self,
        registry: AdapterRegistry,
        templates: TemplateStore,
        limiter: SlidingWindowLimiter,
        recorder: CallRecorder,
        config: AppConfig,
    ) -> None:
        self._registry = registry
        self._templates = templates
        self._limiter = limiter
        self._recorder = recorder
        self._retry = RetryPolicy(**config.retry.model_dump())

    # ---------- 记录 ----------
    def _record(
        self,
        request: UnifiedChatRequest,
        protocol: str,
        request_id: str,
        status: str,
        *,
        usage: Usage | None = None,
        timing: Timing | None = None,
        error_code: str | None = None,
    ) -> None:
        from ..schemas import CallRecord  # 局部导入避免与模块级重复

        self._recorder.append(
            CallRecord(
                request_id=request_id,
                model=request.model,
                protocol=protocol,
                stream=request.stream,
                status=status,
                usage=usage,
                timing=timing,
                error_code=error_code,
                ts=time.time(),
            )
        )

    # ---------- 阶段一：前置（可抛 404/422/429） ----------
    async def prepare(self, request: UnifiedChatRequest, request_id: str) -> PreparedCall:
        try:
            adapter = self._registry.get(request.model)
        except ServiceError as exc:
            self._record(request, "-", request_id, "error", error_code=exc.code.value)
            raise

        if request.prompt_ref is not None:
            try:
                messages = self._templates.render(request.prompt_ref)
            except ServiceError as exc:
                self._record(request, adapter.protocol_name, request_id, "error", error_code=exc.code.value)
                raise
            request = request.model_copy(update={"messages": messages})

        try:
            self._limiter.acquire(request.model)  # 超限在此抛出，不触达上游
        except ServiceError as exc:
            self._record(request, adapter.protocol_name, request_id, "rate_limited", error_code=exc.code.value)
            raise
        return PreparedCall(request_id=request_id, request=request, adapter=adapter)

    async def _backoff(self, attempt: int, prep: PreparedCall) -> None:
        delay = self._retry.delay_seconds(attempt)
        logger.warning(
            "retrying_after_backoff",
            extra={
                "request_id": prep.request_id,
                "model": prep.request.model,
                "retries": attempt + 1,
                "duration_ms": round(delay * 1000, 1),
            },
        )
        await asyncio.sleep(delay)

    # ---------- 阶段二：非流式 ----------
    async def execute(self, prep: PreparedCall) -> UnifiedChatResponse:
        start = time.perf_counter()
        attempt = 0
        response: UnifiedChatResponse | None = None
        while True:
            try:
                response = await prep.adapter.chat(prep.request, prep.request_id)
                break
            except ServiceError as exc:
                if exc.retryable and attempt < self._retry.max_retries:
                    await self._backoff(attempt, prep)
                    attempt += 1
                    continue
                self._record(
                    prep.request, prep.adapter.protocol_name, prep.request_id,
                    "error", timing=Timing(total_ms=round((time.perf_counter() - start) * 1000, 1), retries=attempt),
                    error_code=exc.code.value,
                )
                raise

        assert response is not None
        if prep.request.response_format is not None:
            try:
                json.loads(response.content)
            except json.JSONDecodeError as exc:
                err = ServiceError(
                    ErrorCode.ERR_INVALID_JSON,
                    "上游返回的内容不是合法 JSON",
                    details={"raw_prefix": response.content[:500], "parse_error": str(exc)},
                )
                self._record(
                    prep.request, prep.adapter.protocol_name, prep.request_id,
                    "error", usage=response.usage,
                    timing=Timing(total_ms=round((time.perf_counter() - start) * 1000, 1), retries=attempt),
                    error_code=err.code.value,
                )
                raise err from exc

        total_ms = round((time.perf_counter() - start) * 1000, 1)
        response.timing = Timing(total_ms=total_ms, first_token_ms=total_ms, retries=attempt)
        self._record(
            prep.request, prep.adapter.protocol_name, prep.request_id,
            "ok", usage=response.usage, timing=response.timing,
        )
        logger.info(
            "call_completed",
            extra={
                "request_id": prep.request_id,
                "model": prep.request.model,
                "status": "ok",
                "retries": attempt,
                "duration_ms": total_ms,
            },
        )
        return response

    # ---------- 阶段二：流式 ----------
    def stream_events(self, prep: PreparedCall) -> AsyncIterator[str]:
        """产出 SSE 文本行：data: {UnifiedSSEEvent}\n\n。"""
        return self._stream_events(prep)

    async def _stream_events(self, prep: PreparedCall) -> AsyncIterator[str]:
        def sse(event: UnifiedSSEEvent) -> str:
            return f"data: {event.model_dump_json()}\n\n"

        start = time.perf_counter()
        first_token_ms: float | None = None
        attempt = 0
        usage: Usage | None = None
        buffering = prep.request.response_format is not None  # 结构化流式：缓冲后校验（见模块 docstring）
        parts: list[str] = []

        while True:
            emitted_any = False
            upstream = prep.adapter.chat_stream(prep.request, prep.request_id)
            try:
                async for event in upstream:
                    if event.type == "chunk":
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - start) * 1000, 1)
                        emitted_any = True
                        if buffering:
                            parts.append(event.delta or "")
                        else:
                            yield sse(event)
                    elif event.type == "done":
                        usage = event.usage or Usage()
                break  # 正常结束
            except ServiceError as exc:
                if exc.retryable and not emitted_any and attempt < self._retry.max_retries:
                    await self._backoff(attempt, prep)
                    attempt += 1
                    continue
                total_ms = round((time.perf_counter() - start) * 1000, 1)
                self._record(
                    prep.request, prep.adapter.protocol_name, prep.request_id,
                    "error", timing=Timing(total_ms=total_ms, first_token_ms=first_token_ms, retries=attempt),
                    error_code=exc.code.value,
                )
                yield sse(
                    UnifiedSSEEvent(
                        type="error",
                        request_id=prep.request_id,
                        error=ErrorBody(
                            code=exc.code.value,
                            message=exc.message,
                            request_id=prep.request_id,
                            details=exc.details,
                        ),
                    )
                )
                return
            except Exception as exc:  # 未预期异常也以统一事件收尾，避免流悬挂
                total_ms = round((time.perf_counter() - start) * 1000, 1)
                self._record(
                    prep.request, prep.adapter.protocol_name, prep.request_id,
                    "error", timing=Timing(total_ms=total_ms, first_token_ms=first_token_ms, retries=attempt),
                    error_code=ErrorCode.ERR_INTERNAL.value,
                )
                yield sse(
                    UnifiedSSEEvent(
                        type="error",
                        request_id=prep.request_id,
                        error=ErrorBody(
                            code=ErrorCode.ERR_INTERNAL.value,
                            message=f"服务内部错误：{exc}",
                            request_id=prep.request_id,
                        ),
                    )
                )
                return
            finally:
                await upstream.aclose()

        total_ms = round((time.perf_counter() - start) * 1000, 1)
        if buffering:
            assembled = "".join(parts)
            try:
                json.loads(assembled)
            except json.JSONDecodeError as exc:
                err = ServiceError(
                    ErrorCode.ERR_INVALID_JSON,
                    "上游流式返回的内容不是合法 JSON",
                    details={"raw_prefix": assembled[:500], "parse_error": str(exc)},
                )
                self._record(
                    prep.request, prep.adapter.protocol_name, prep.request_id,
                    "error", usage=usage,
                    timing=Timing(total_ms=total_ms, first_token_ms=first_token_ms, retries=attempt),
                    error_code=err.code.value,
                )
                yield sse(
                    UnifiedSSEEvent(
                        type="error",
                        request_id=prep.request_id,
                        error=ErrorBody(
                            code=err.code.value,
                            message=err.message,
                            request_id=prep.request_id,
                            details=err.details,
                        ),
                    )
                )
                return
            if assembled:
                yield sse(UnifiedSSEEvent(type="chunk", request_id=prep.request_id, delta=assembled))

        timing = Timing(total_ms=total_ms, first_token_ms=first_token_ms, retries=attempt)
        self._record(
            prep.request, prep.adapter.protocol_name, prep.request_id,
            "ok", usage=usage, timing=timing,
        )
        logger.info(
            "call_completed",
            extra={
                "request_id": prep.request_id,
                "model": prep.request.model,
                "status": "ok",
                "retries": attempt,
                "duration_ms": total_ms,
            },
        )
        yield sse(UnifiedSSEEvent(type="done", request_id=prep.request_id, usage=usage or Usage(), timing=timing))
