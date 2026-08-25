"""按模型独立限流：滑动窗口（PRD FR-6）。

单事件循环内 prune→check→append 之间无 await 间隙，天然原子，无需加锁。
"""
from __future__ import annotations

import time
from collections import deque

from ..config import RateLimitConfig
from ..errors import ErrorCode, ServiceError


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._rules: dict[str, RateLimitConfig] = {}
        self._hits: dict[str, deque[float]] = {}

    def register(self, model_id: str, rule: RateLimitConfig) -> None:
        self._rules[model_id] = rule
        self._hits.setdefault(model_id, deque())

    def acquire(self, model_id: str) -> None:
        """窗口内配额用尽时抛 ERR_RATE_LIMITED（429），由调用方记录并直接返回客户端。"""
        rule = self._rules[model_id]
        hits = self._hits[model_id]
        now = time.monotonic()
        boundary = now - rule.window_seconds
        while hits and hits[0] <= boundary:
            hits.popleft()
        if len(hits) >= rule.limit:
            retry_after = max(0.0, hits[0] + rule.window_seconds - now)
            raise ServiceError(
                ErrorCode.ERR_RATE_LIMITED,
                f"模型 {model_id} 触发限流：{rule.limit} 次/{rule.window_seconds}s",
                details={
                    "limit": rule.limit,
                    "window_seconds": rule.window_seconds,
                    "retry_after_seconds": round(retry_after, 2),
                },
            )
        hits.append(now)
