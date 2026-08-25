"""OpenAI Chat Completions 协议（POST /v1/chat/completions）。

- ChatCompletionsClient：Adaptee，只说“Chat Completions 方言”
  （Bearer 鉴权、messages 请求体、chat.completion.chunk 流式事件、prompt/completion_tokens 用量）。
- ChatCompletionsAdapter：Adapter（组合 Adaptee，构造器注入），负责统一 ⇄ 原生双向翻译。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Optional

import httpx

from ..config import PROTO_CHAT, ModelConfig
from ..errors import UpstreamError, from_upstream
from ..schemas import UnifiedChatRequest, UnifiedChatResponse, UnifiedSSEEvent, Usage
from .base import ModelAdapter


class ChatCompletionsClient:
    """Adaptee：原生协议客户端。不做任何翻译，出错抛 UpstreamError。"""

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
        return f"{self._base_url}/chat/completions"

    async def invoke(self, native_request: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._http.post(self._url(), json=native_request, headers=self._headers())
        except httpx.TimeoutException as exc:  # 含 Connect/Read/Write/Pool Timeout
            raise UpstreamError(0, str(exc), timeout=True) from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(0, str(exc), network=True) from exc
        if resp.status_code >= 400:
            raise UpstreamError(resp.status_code, resp.text)
        return resp.json()

    async def invoke_stream(self, native_request: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """解析原生 SSE（仅 data: 行，[DONE] 结束），产出原生事件 dict。"""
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
                    if payload == "[DONE]":
                        break
                    if payload:
                        yield json.loads(payload)
        except httpx.TimeoutException as exc:
            raise UpstreamError(0, str(exc), timeout=True) from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(0, str(exc), network=True) from exc

    async def aclose(self) -> None:
        await self._http.aclose()


class ChatCompletionsAdapter(ModelAdapter):
    protocol_name = PROTO_CHAT

    def __init__(self, model_id: str, config: ModelConfig, client: ChatCompletionsClient) -> None:
        super().__init__(model_id, config)
        self._client = client  # 组合 Adaptee（对象适配器，非继承）

    # ---------- 统一 → 原生（architecture §5.1） ----------
    def _to_native(self, request: UnifiedChatRequest, *, stream: bool) -> dict[str, Any]:
        native: dict[str, Any] = {
            "model": self.config.upstream_model or self.model_id,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages or []],
            "max_tokens": request.max_tokens or self.config.default_max_tokens,
        }
        if request.temperature is not None:
            native["temperature"] = request.temperature
        if stream:
            native["stream"] = True
            native["stream_options"] = {"include_usage": True}  # 让末 chunk 携带 usage
        if request.response_format is not None:
            native["response_format"] = {"type": "json_object"}  # 原生支持，直传
        return native

    # ---------- 原生 → 统一（architecture §5.2） ----------
    def _usage_from_native(self, native_usage: dict[str, Any]) -> Usage:
        return Usage(
            input_tokens=int(native_usage.get("prompt_tokens") or 0),
            output_tokens=int(native_usage.get("completion_tokens") or 0),
        )

    def _to_unified(self, native: dict[str, Any], request_id: str) -> UnifiedChatResponse:
        choices = native.get("choices") or []
        content = ""
        if choices:
            content = (choices[0].get("message") or {}).get("content") or ""
        return UnifiedChatResponse(
            id=request_id,
            model=self.model_id,
            protocol=self.protocol_name,
            content=content,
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
                choices = event.get("choices") or []
                delta_text = ""
                if choices:
                    delta_text = (choices[0].get("delta") or {}).get("content") or ""
                if delta_text:
                    yield UnifiedSSEEvent(type="chunk", request_id=request_id, delta=delta_text)
                if event.get("usage"):
                    usage = self._usage_from_native(event["usage"])
            yield UnifiedSSEEvent(type="done", request_id=request_id, usage=usage or Usage())
        except UpstreamError as exc:
            raise from_upstream(exc) from exc

    async def aclose(self) -> None:
        await self._client.aclose()
