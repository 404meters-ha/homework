"""pytest 公共设施：把 week1 目录加入 sys.path，并提供 mock 上游工厂。"""
from __future__ import annotations

import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.config import ModelConfig  # noqa: E402


def sse_body(*events: dict | str, done: bool = False) -> bytes:
    """把事件 dict 序列化为 OpenAI 风格 SSE 字节流（data: 行）。"""
    lines = []
    for ev in events:
        lines.append(f"data: {json.dumps(ev, ensure_ascii=False)}")
    if done:
        lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode("utf-8")


def anthropic_sse(*pairs: tuple[str, dict]) -> bytes:
    """Anthropic 风格 SSE：event:/data: 成对。"""
    lines = []
    for event_name, payload in pairs:
        lines.append(f"event: {event_name}")
        lines.append(f"data: {json.dumps(payload, ensure_ascii=False)}")
    return ("\n\n".join(lines) + "\n\n").encode("utf-8")


class Captured:
    """捕获发往“上游”的请求，便于断言原生协议组装是否正确。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]

    @property
    def last_body(self) -> dict:
        return self.bodies[-1]


def make_transport(handler, captured: Captured) -> httpx.MockTransport:
    def transport(request: httpx.Request) -> httpx.Response:
        captured.requests.append(request)
        try:
            captured.bodies.append(json.loads(request.content))
        except json.JSONDecodeError:
            captured.bodies.append({})
        return handler(request)

    return httpx.MockTransport(transport)


def model_config(protocol: str, **overrides) -> ModelConfig:
    params = dict(
        protocol=protocol,
        base_url="https://up.example.com/v1",
        api_key_env="TEST_API_KEY",
        default_max_tokens=512,
    )
    params.update(overrides)
    return ModelConfig(**params)
