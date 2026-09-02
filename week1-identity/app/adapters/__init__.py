"""AdapterRegistry —— 协议→适配器绑定与 model 路由（等价 Java 的工厂注册表）。

build_adapter/build_registry 是整个服务里唯一出现具体适配器类的地方（组合根）。
"""
from __future__ import annotations

import logging

from ..config import PROTO_CHAT, PROTO_MESSAGES, PROTO_RESPONSES, AppConfig, ModelConfig
from ..errors import ErrorCode, ServiceError
from .base import ModelAdapter
from .chat_completions import ChatCompletionsAdapter, ChatCompletionsClient
from .messages import MessagesAdapter, MessagesClient
from .responses import ResponsesAdapter, ResponsesClient

logger = logging.getLogger("week1.service")

__all__ = [
    "AdapterRegistry",
    "ModelAdapter",
    "build_registry",
    "ChatCompletionsAdapter",
    "ResponsesAdapter",
    "MessagesAdapter",
]


def build_adapter(model_id: str, config: ModelConfig, http_timeout: float) -> ModelAdapter:
    """按协议实例化 Adaptee 并注入 Adapter（对象适配器 + 构造器注入）。"""
    api_key = config.api_key
    if not api_key:
        logger.warning("model_missing_api_key", extra={"status": model_id})
    if config.protocol == PROTO_CHAT:
        client = ChatCompletionsClient(config.base_url, api_key, http_timeout)
        return ChatCompletionsAdapter(model_id, config, client)
    if config.protocol == PROTO_RESPONSES:
        client = ResponsesClient(config.base_url, api_key, http_timeout)
        return ResponsesAdapter(model_id, config, client)
    if config.protocol == PROTO_MESSAGES:
        client = MessagesClient(config.base_url, api_key, http_timeout)
        return MessagesAdapter(model_id, config, client)
    raise ServiceError(ErrorCode.ERR_INTERNAL, f"未知协议：{config.protocol}")


class AdapterRegistry:
    """model_id → ModelAdapter 实例的运行时绑定。"""

    def __init__(self) -> None:
        self._adapters: dict[str, ModelAdapter] = {}

    def register(self, model_id: str, adapter: ModelAdapter) -> None:
        self._adapters[model_id] = adapter

    def get(self, model_id: str) -> ModelAdapter:
        adapter = self._adapters.get(model_id)
        if adapter is None:
            raise ServiceError(ErrorCode.ERR_MODEL_NOT_FOUND, f"模型不存在或未配置：{model_id}")
        return adapter

    def models(self) -> list[str]:
        return sorted(self._adapters)

    async def aclose(self) -> None:
        for adapter in self._adapters.values():
            await adapter.aclose()


def build_registry(config: AppConfig) -> AdapterRegistry:
    registry = AdapterRegistry()
    for model_id, model_cfg in config.models.items():
        registry.register(model_id, build_adapter(model_id, model_cfg, config.http.timeout_seconds))
    return registry
