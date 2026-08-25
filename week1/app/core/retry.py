"""指数退避重试策略（PRD FR-6：最多重试 3 次，1s → 2s → 4s，含抖动）。"""
from __future__ import annotations

import random


class RetryPolicy:
    def __init__(self, max_retries: int = 3, base_delay_ms: int = 1000, jitter: float = 0.3) -> None:
        self.max_retries = max_retries
        self.base_delay_ms = base_delay_ms
        self.jitter = jitter

    def delay_seconds(self, attempt: int) -> float:
        """attempt 从 0 开始：第 1 次重试等 base×1，第 2 次 base×2，第 3 次 base×4，
        各乘 (1 ± jitter)。jitter=0 时为精确指数序列（单测用）。"""
        factor = 2 ** attempt
        delay_ms = self.base_delay_ms * factor
        if self.jitter:
            delay_ms *= 1 + random.uniform(-self.jitter, self.jitter)
        return max(0.0, delay_ms / 1000.0)
