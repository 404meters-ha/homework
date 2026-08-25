"""统一数据模型 —— 全服务唯一的请求/响应契约（PRD FR-1，architecture §4）。

客户端与业务层只认识这里定义的形状；三种协议的原生结构一律不出适配器层。
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

Role = Literal["system", "user", "assistant"]


class Message(BaseModel):
    role: Role
    content: str


class ResponseFormat(BaseModel):
    type: Literal["json_object"] = "json_object"


class PromptRef(BaseModel):
    """提示词模板引用（PRD FR-4）：version 可为语义化版本号或 latest。"""

    name: str
    version: str = "latest"
    variables: dict[str, str] = Field(default_factory=dict)


class UnifiedChatRequest(BaseModel):
    model: str
    messages: Optional[list[Message]] = None
    prompt_ref: Optional[PromptRef] = None
    stream: bool = False
    response_format: Optional[ResponseFormat] = None
    max_tokens: Optional[int] = Field(default=None, gt=0)
    temperature: Optional[float] = Field(default=None, ge=0, le=2)

    @model_validator(mode="after")
    def _messages_xor_prompt_ref(self) -> "UnifiedChatRequest":
        if (self.messages is None) == (self.prompt_ref is None):
            raise ValueError("messages 与 prompt_ref 必须提供且只能提供其中之一")
        return self


class Usage(BaseModel):
    """Token 四分类统一口径（PRD FR-5；各协议字段映射见 architecture §5.2）。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class Timing(BaseModel):
    total_ms: float = 0.0
    first_token_ms: Optional[float] = None  # TTFT；非流式 = 首个完整响应到达时间
    retries: int = 0


class ErrorBody(BaseModel):
    """统一错误体（PRD FR-6）：{"error": {code, message, request_id, details}}。"""

    code: str
    message: str
    request_id: str = "-"
    details: dict = Field(default_factory=dict)


class UnifiedChatResponse(BaseModel):
    id: str
    model: str
    protocol: str
    content: str
    usage: Usage = Field(default_factory=Usage)
    timing: Timing = Field(default_factory=Timing)


class UnifiedSSEEvent(BaseModel):
    """统一流式事件（PRD FR-2）：chunk / done / error。"""

    type: Literal["chunk", "done", "error"]
    request_id: str
    delta: Optional[str] = None
    usage: Optional[Usage] = None
    timing: Optional[Timing] = None
    error: Optional[ErrorBody] = None


class CallRecord(BaseModel):
    """单次调用记录（PRD FR-5）：成功、失败、被限流一律落账。"""

    request_id: str
    model: str
    protocol: str
    stream: bool
    status: Literal["ok", "error", "rate_limited"]
    usage: Optional[Usage] = None
    timing: Optional[Timing] = None
    error_code: Optional[str] = None
    ts: float
