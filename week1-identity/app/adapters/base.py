"""Target —— 统一适配器抽象（Java interface 的 Python 对应物：ABC + abstractmethod）。

业务层（orchestrator / api）只允许依赖本抽象，不允许 import 任何具体适配器
（组合根 app/main.py 除外）——即 Java 的“面向接口编程”。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from ..config import ModelConfig
from ..schemas import UnifiedChatRequest, UnifiedChatResponse, UnifiedSSEEvent


class ModelAdapter(ABC):
    #: 协议名（子类声明，如 "openai-responses"），用于响应与调用记录
    protocol_name: str = "unknown"

    def __init__(self, model_id: str, config: ModelConfig) -> None:
        self.model_id = model_id
        self.config = config

    @abstractmethod
    async def chat(self, request: UnifiedChatRequest, request_id: str) -> UnifiedChatResponse:
        """非流式：统一请求 → 原生请求 → 调用 → 原生响应 → 统一响应。"""

    @abstractmethod
    def chat_stream(self, request: UnifiedChatRequest, request_id: str) -> AsyncIterator[UnifiedSSEEvent]:
        """流式：统一请求 → 原生请求 → 原生 SSE 事件流 → 统一事件流（chunk/done）。"""

    async def aclose(self) -> None:
        """释放底层连接；持有 Adaptee 连接的子类覆写。"""
        return None
