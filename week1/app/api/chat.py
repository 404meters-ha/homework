"""POST /api/v1/chat —— 统一调用入口（非流式 + SSE 流式）。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..core.orchestrator import Orchestrator
from ..schemas import UnifiedChatRequest

router = APIRouter(tags=["chat"])


@router.post("/chat")
async def chat(payload: UnifiedChatRequest, request: Request):
    orchestrator: Orchestrator = request.app.state.orchestrator
    prep = await orchestrator.prepare(payload, request.state.request_id)
    if payload.stream:
        return StreamingResponse(
            orchestrator.stream_events(prep),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Request-ID": prep.request_id},
        )
    return await orchestrator.execute(prep)
