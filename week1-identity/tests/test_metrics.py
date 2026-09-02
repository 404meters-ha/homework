"""聚合指标：总数/成功率/按模型 token 分类/延迟统计（PRD AC5.1）。"""
from __future__ import annotations

from app.observability.metrics import MetricsAggregator
from app.observability.recorder import CallRecorder
from app.schemas import CallRecord, Timing, Usage


def record(model: str, status: str = "ok", *, input_tokens: int = 0, output_tokens: int = 0,
           total_ms: float = 0.0, ttft: float | None = None, retries: int = 0, stream: bool = False) -> CallRecord:
    return CallRecord(
        request_id=f"req-{model}-{status}-{input_tokens}-{total_ms}",
        model=model,
        protocol="openai-chat-completions",
        stream=stream,
        status=status,
        usage=Usage(input_tokens=input_tokens, output_tokens=output_tokens) if status == "ok" else None,
        timing=Timing(total_ms=total_ms, first_token_ms=ttft, retries=retries),
        ts=1756100000.0,
    )


def test_summarize_aggregates_by_model():
    recorder = CallRecorder()
    recorder.append(record("pro", input_tokens=10, output_tokens=5, total_ms=100, ttft=50))
    recorder.append(record("pro", input_tokens=20, output_tokens=15, total_ms=300, ttft=80, retries=1))
    recorder.append(record("flash", input_tokens=7, output_tokens=3, total_ms=200, ttft=120, stream=True))
    recorder.append(record("flash", status="rate_limited", total_ms=0.5))
    recorder.append(record("flash", status="error", total_ms=2.0))

    summary = MetricsAggregator.summarize(recorder.snapshot())

    assert summary["total"]["calls"] == 5
    assert summary["total"]["ok"] == 3
    assert summary["total"]["rate_limited"] == 1
    assert summary["total"]["error"] == 1
    assert summary["total"]["retries"] == 1
    assert summary["total"]["success_rate"] == 0.6

    pro = summary["models"]["pro"]
    assert pro["calls"] == 2
    assert pro["usage"] == {"input_tokens": 30, "output_tokens": 20, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert pro["timing"]["avg_total_ms"] == 200.0
    assert pro["timing"]["p95_total_ms"] == 300.0
    assert pro["timing"]["avg_first_token_ms"] == 65.0

    flash = summary["models"]["flash"]
    assert flash["rate_limited"] == 1
    # 失败/限流调用的 usage 不计入 token 合计
    assert flash["usage"]["input_tokens"] == 7


def test_recorder_recent_returns_newest_first():
    recorder = CallRecorder()
    for i in range(5):
        recorder.append(record("pro", total_ms=float(i)))
    recent = recorder.recent(limit=3)
    assert [r.timing.total_ms for r in recent] == [4.0, 3.0, 2.0]
