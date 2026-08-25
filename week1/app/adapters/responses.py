"""OpenAI Responses 协议（POST /v1/responses）。

- ResponsesClient：Adaptee（Bearer 鉴权、input 请求体、response.output_text.delta 流式事件）。
- ResponsesAdapter：Adapter。协议特有点：system 走顶层 instructions、max_output_tokens、
  content 从 output[].content[].text 拼接、json 约束走 text.format。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Optional

import httpx

from ..config import PROTO_RESPONSES, ModelConfig
from ..errors import ErrorCode, ServiceError, UpstreamError, from_upstream
from ..schemas import UnifiedChatRequest, UnifiedChatResponse, UnifiedSSEEvent, Usage
from .base import ModelAdapter


class ResponsesClient:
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
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    def _url(self) -> str:
        return f"{self._base_url}/responses"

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
        """Responses 的 SSE 同样只有 data: 行（JSON 内 type 字段区分事件）。"""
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


class ResponsesAdapter(ModelAdapter):
    protocol_name = PROTO_RESPONSES

    def __init__(self, model_id: str, config: ModelConfig, client: ResponsesClient) -> None:
        super().__init__(model_id, config)
        self._client = client

    # ---------- 统一 → 原生（architecture §5.1） ----------
    def _to_native(self, request: UnifiedChatRequest, *, stream: bool) -> dict[str, Any]:
        messages = request.messages or []
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        input_items = [
            {"role": "assistant" if m.role == "assistant" else "user", "content": m.content}
            for m in messages
            if m.role != "system"
        ]
        native: dict[str, Any] = {
            "model": self.config.upstream_model or self.model_id,
            "input": input_items,
            "max_output_tokens": request.max_tokens or self.config.default_max_tokens,
        }
        if system:
            native["instructions"] = system
        if request.temperature is not None:
            native["temperature"] = request.temperature
        if stream:
            native["stream"] = True
        if request.response_format is not None:
            native["text"] = {"format": {"type": "json_object"}}
        return native

    # ---------- 原生 → 统一（architecture §5.2） ----------
    @staticmethod
    def _extract_content(native: dict[str, Any]) -> str:
        parts: list[str] = []
        for item in native.get("output") or []:
            if item.get("type") != "message":
                continue
            for block in item.get("content") or []:
                if block.get("type") == "output_text":
                    parts.append(block.get("text") or "")
        return "".join(parts)

    @staticmethod
    def _usage_from_native(native_usage: dict[str, Any]) -> Usage:
        return Usage(
            input_tokens=int(native_usage.get("input_tokens") or 0),
            output_tokens=int(native_usage.get("output_tokens") or 0),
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
        usage: Optional[Usage] = None
        try:
            async for event in self._client.invoke_stream(self._to_native(request, stream=True)):
                event_type = event.get("type") or ""
                if event_type == "response.output_text.delta":
                    delta = event.get("delta") or ""
                    if delta:
                        yield UnifiedSSEEvent(type="chunk", request_id=request_id, delta=delta)
                elif event_type in ("response.completed", "response.incomplete"):
                    # incomplete（如触达 max_output_tokens）同样携带最终 usage，一并读取
                    response_obj = event.get("response") or {}
                    usage = self._usage_from_native(response_obj.get("usage") or {})
                elif event_type in ("error", "response.failed"):
                    raise ServiceError(
                        ErrorCode.ERR_UPSTREAM_SERVER,
                        "上游流式返回错误事件",
                        details={"event": event},
                    )
            yield UnifiedSSEEvent(type="done", request_id=request_id, usage=usage or Usage())
        except UpstreamError as exc:
            raise from_upstream(exc) from exc

    async def aclose(self) -> None:
        await self._client.aclose()
