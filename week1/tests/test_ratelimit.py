"""限流器单元测试：窗口拒绝 / 窗口滑动恢复 / 模型隔离（PRD AC6.1）。"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.config import RateLimitConfig
from app.core.ratelimit import SlidingWindowLimiter
from app.errors import ErrorCode, ServiceError


def test_reject_when_window_full():
    limiter = SlidingWindowLimiter()
    limiter.register("m1", RateLimitConfig(limit=2, window_seconds=60))
    limiter.acquire("m1")
    limiter.acquire("m1")
    with pytest.raises(ServiceError) as ei:
        limiter.acquire("m1")
    assert ei.value.code == ErrorCode.ERR_RATE_LIMITED
    assert ei.value.http_status == 429
    assert ei.value.details["limit"] == 2


def test_window_slides_and_recovers():
    limiter = SlidingWindowLimiter()
    limiter.register("m1", RateLimitConfig(limit=1, window_seconds=0.05))
    limiter.acquire("m1")
    with pytest.raises(ServiceError):
        limiter.acquire("m1")
    time.sleep(0.06)
    limiter.acquire("m1")  # 窗口滑出后恢复


def test_models_are_independent():
    limiter = SlidingWindowLimiter()
    limiter.register("pro", RateLimitConfig(limit=1, window_seconds=60))
    limiter.register("flash", RateLimitConfig(limit=1, window_seconds=60))
    limiter.acquire("pro")
    with pytest.raises(ServiceError):
        limiter.acquire("pro")
    limiter.acquire("flash")  # 另一模型不受影响


def test_retry_after_seconds_in_details():
    limiter = SlidingWindowLimiter()
    limiter.register("m", RateLimitConfig(limit=1, window_seconds=60))
    limiter.acquire("m")
    with pytest.raises(ServiceError) as ei:
        limiter.acquire("m")
    assert 0 < ei.value.details["retry_after_seconds"] <= 60
