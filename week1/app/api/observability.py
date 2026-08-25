"""可观测查询 API（PRD FR-5）：聚合指标 + 调用明细。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from ..observability.metrics import MetricsAggregator
from ..observability.recorder import CallRecorder

router = APIRouter(tags=["observability"])


@router.get("/metrics")
async def metrics(request: Request):
    recorder: CallRecorder = request.app.state.recorder
    return MetricsAggregator.summarize(recorder.snapshot())


@router.get("/calls")
async def calls(request: Request, limit: int = Query(default=50, ge=1, le=1000)):
    recorder: CallRecorder = request.app.state.recorder
    return {"calls": [r.model_dump() for r in recorder.recent(limit)]}
