"""DeepSeek LLM 客户端：OpenAI SDK 兼容方式 + 流式输出。"""

from __future__ import annotations

import os
from typing import Callable

from openai import AsyncOpenAI

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-v4-flash"


class LLMConfigError(RuntimeError):
    """缺少 DEEPSEEK_API_KEY 等配置错误。"""


class DeepSeekLLM:
    """对 AgentLoop 暴露的最小接口：chat(messages, on_delta) -> 完整文本。"""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = DEFAULT_MODEL,
    ) -> None:
        api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
        if not api_key:
            raise LLMConfigError(
                "未找到 API Key：请先设置环境变量 DEEPSEEK_API_KEY"
                "（PowerShell: $env:DEEPSEEK_API_KEY=\"sk-...\"；"
                "bash: export DEEPSEEK_API_KEY=sk-...）"
            )
        self.model = model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or os.environ.get("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL),
        )

    async def chat(
        self,
        messages: list[dict],
        on_delta: Callable[[str], None] | None = None,
    ) -> str:
        """流式请求一轮补全，逐片段回调 on_delta，返回拼接后的完整文本。"""
        stream = await self._client.chat.completions.create(
            model=self.model,
            messages=messages,
            stream=True,
            extra_body={"thinking": {"type": "disabled"}},  # 关闭思考过程
        )
        chunks: list[str] = []
        try:
            async for event in stream:
                if not event.choices:
                    continue
                piece = event.choices[0].delta.content
                if piece:
                    chunks.append(piece)
                    if on_delta is not None:
                        on_delta(piece)
        finally:
            await stream.close()  # 显式关闭，避免连接池 asyncgen 泄漏告警
        return "".join(chunks)
