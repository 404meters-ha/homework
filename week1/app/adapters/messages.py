"""Anthropic Messages 协议（POST /v1/messages）。

- MessagesClient：Adaptee（x-api-key + anthropic-version 头、event:/data: 成对 SSE、
  usage 分散在 message_start 与 message_delta 两段、cache 读写分类 token）。
- MessagesAdapter：Adapter。协议特有点：system 是顶层字段、max_tokens 必填、
  无原生 response_format → system 指令注入 + 出口校验兜底。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Optional

import httpx

from ..config import PROTO_MESSAGES, ModelConfig
from ..errors import ErrorCode, ServiceError, UpstreamError, from_upstream
from ..schemas import UnifiedChatRequest, UnifiedChatResponse, UnifiedSSEEvent, Usage
from .base import ModelAdapter

#: Anthropic 无原生 response_format，靠 system 指令约束 + 服务端出口强校验（PRD FR-3）
JSON_INSTRUCTION = "只输出一个合法的 JSON 对象，不要包含任何解释性文字、Markdown 或代码块标记。"


class MessagesClient:
    """Adaptee：原生协议客户端。"""

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str],
        timeout: float = 120.0,
        http: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._http = http or httpx.AsyncClient(timeout=timeout)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key or ""

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }

    def _url(self) -> str:
        return f"{self._base_url}/messages"

    async def invoke(self, native_request: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._http.post(self._url(), json=native_request, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise UpstreamError(0, str(exc), timeout=True) from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(0, str(exc), network=True) from exc
        if resp.status_code >= 400:
            raise UpstreamError(resp.status_code, resp.text)
        return resp.json()

    async def invoke_stream(self, native_request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """Anthropic SSE 为 event:/data: 成对出现；只取 data: 行（JSON 内含 type）。"""
        try:
            async with self._http.stream(
                "POST", self._url(), json=native_request, headers=self._headers()
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    raise UpstreamError(resp.status_code, body)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload:
                        yield json.loads(payload)
        except httpx.TimeoutException as exc:
            raise UpstreamError(0, str(exc), timeout=True) from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(0, str(exc), network=True) from exc

    async def aclose(self) -> None:
        await self._http.aclose()


class MessagesAdapter(ModelAdapter):
    protocol_name = PROTO_MESSAGES

    def __init__(self, model_id: str, config: ModelConfig, client: MessagesClient) -> None:
        super().__init__(model_id, config)
        self._client = client

    # ---------- 统一 → 原生（architecture §5.1） ----------
    def _to_native(self, request: UnifiedChatRequest, *, stream: bool) -> dict[str, Any]:
        messages = request.messages or []
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        if request.response_format is not None and system == "":
            system = JSON_INSTRUCTION
        elif request.response_format is not None:
            system = f"{system}\n\n{JSON_INSTRUCTION}"
        native: dict[str, Any] = {
            "model": self.config.upstream_model or self.model_id,
            "max_tokens": request.max_tokens or self.config.default_max_tokens,  # 协议必填
            "messages": [
                {"role": m.role, "content": m.content} for m in messages if m.role != "system"
            ],
        }
        if system:
            native["system"] = system  # system 是顶层字段，不是消息角色
        if request.temperature is not None:
            native["temperature"] = request.temperature
        if stream:
            native["stream"] = True
        return native

    # ---------- 原生 → 统一（architecture §5.2） ----------
    @staticmethod
    def _extract_content(native: dict[str, Any]) -> str:
        return "".join(
            block.get("text") or ""
            for block in native.get("content") or []
            if block.get("type") == "text"
        )

    @staticmethod
    def _usage_from_native(native_usage: dict[str, Any], base: Optional[Usage] = None) -> Usage:
        """合并 usage：Anthropic 流式把 input/cache 放 message_start、output 放 message_delta。"""
        return Usage(
            input_tokens=int(native_usage.get("input_tokens") or (base.input_tokens if base else 0)),
            output_tokens=int(native_usage.get("output_tokens") or (base.output_tokens if base else 0)),
            cache_read_tokens=int(
                native_usage.get("cache_read_input_tokens") or (base.cache_read_tokens if base else 0)
            ),
            cache_write_tokens=int(
                native_usage.get("cache_creation_input_tokens")
                or (base.cache_write_tokens if base else 0)
            ),
        )

    def _to_unified(self, native: dict[str, Any], request_id: str) -> UnifiedChatResponse:
        return UnifiedChatResponse(
            id=request_id,
            model=self.model_id,
            protocol=self.protocol_name,
            content=self._extract_content(native),
            usage=self._usage_from_native(native.get("usage") or {}),
        )

    async def chat(self, request: UnifiedChatRequest, request_id: str) -> UnifiedChatResponse:
        try:
            native = await self._client.invoke(self._to_native(request, stream=False))
        except UpstreamError as exc:
            raise from_upstream(exc) from exc
        return self._to_unified(native, request_id)

    async def chat_stream(self, request: UnifiedChatRequest, request_id: str) -> AsyncIterator[UnifiedSSEEvent]:
        usage = Usage()
        try:
            async for event in self._client.invoke_stream(self._to_native(request, stream=True)):
                event_type = event.get("type") or ""
                if event_type == "message_start":
                    message = event.get("message") or {}
                    usage = self._usage_from_native(message.get("usage") or {})
                elif event_type == "content_block_delta":
                    delta = event.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield UnifiedSSEEvent(type="chunk", request_id=request_id, delta=delta["text"])
                elif event_type == "message_delta":
                    # output_tokens 为累计值；input/cache 沿用 message_start 的值
                    usage = self._usage_from_native(event.get("usage") or {}, base=usage)
                elif event_type == "error":
                    raise ServiceError(
                        ErrorCode.ERR_UPSTREAM_SERVER,
                        "上游流式返回错误事件",
                        details={"event": event},
                    )
            yield UnifiedSSEEvent(type="done", request_id=request_id, usage=usage)
        except UpstreamError as exc:
            raise from_upstream(exc) from exc

    async def aclose(self) -> None:
        await self._client.aclose()
