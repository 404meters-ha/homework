"""配置加载：config.yaml（不含密钥）+ 环境变量（models.*.api_key_env 引用变量名）。

CONFIG=verify 时加载 config.verify.yaml（限流阈值调低，用于验收 429）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

PROTO_CHAT = "openai-chat-completions"
PROTO_RESPONSES = "openai-responses"
PROTO_MESSAGES = "anthropic-messages"
ProtocolName = Literal[PROTO_CHAT, PROTO_RESPONSES, PROTO_MESSAGES]

BASE_DIR = Path(__file__).resolve().parent


class RateLimitConfig(BaseModel):
    limit: int = 20
    window_seconds: float = 60


class ModelConfig(BaseModel):
    protocol: ProtocolName
    base_url: str
    api_key_env: str
    upstream_model: Optional[str] = None  # 上游真实模型名，缺省等于对外 model id
    default_max_tokens: int = 1024
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)

    @property
    def api_key(self) -> Optional[str]:
        return os.getenv(self.api_key_env) or None


class RetryConfig(BaseModel):
    max_retries: int = 3
    base_delay_ms: int = 1000
    jitter: float = 0.3


class HttpConfig(BaseModel):
    timeout_seconds: float = 120.0


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class AppConfig(BaseModel):
    models: dict[str, ModelConfig]
    retry: RetryConfig = Field(default_factory=RetryConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)

    def missing_api_keys(self) -> dict[str, str]:
        """返回缺少 key 的模型：{model_id: api_key_env}，供启动告警。"""
        return {mid: m.api_key_env for mid, m in self.models.items() if not m.api_key}


def load_config() -> AppConfig:
    profile = os.getenv("CONFIG", "default").strip().lower()
    filename = "config.yaml" if profile in ("", "default") else f"config.{profile}.yaml"
    path = BASE_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在：{path}")
    load_dotenv(BASE_DIR.parent / ".env")  # 本地 .env（若存在）读入环境变量，不存在的文件会被静默忽略
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return AppConfig.model_validate(data)
