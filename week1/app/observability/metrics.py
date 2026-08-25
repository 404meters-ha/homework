"""聚合指标：按模型分组的 token 四分类、延迟/TTFT（avg+P95）、重试与限流计数（PRD FR-5）。"""
from __future__ import annotations

from typing import Iterable

from ..schemas import CallRecord


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))
    return ordered[idx]


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def _timing_block(total: list[float], ttft: list[float]) -> dict:
    return {
        "avg_total_ms": _avg(total),
        "p95_total_ms": _percentile(total, 0.95),
        "avg_first_token_ms": _avg(ttft),
        "p95_first_token_ms": _percentile(ttft, 0.95),
    }


class MetricsAggregator:
    @staticmethod
    def summarize(records: Iterable[CallRecord]) -> dict:
        records = list(records)
        totals = {"calls": 0, "ok": 0, "error": 0, "rate_limited": 0, "retries": 0}
        by_model: dict[str, dict] = {}
        for r in records:
            model = by_model.setdefault(
                r.model,
                {
                    "calls": 0,
                    "ok": 0,
                    "error": 0,
                    "rate_limited": 0,
                    "retries": 0,
                    "usage": {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                    },
                    "_total_ms": [],
                    "_ttft_ms": [],
                },
            )
            model["calls"] += 1
            model[r.status] += 1
            if r.timing is not None:
                model["retries"] += r.timing.retries
                model["_total_ms"].append(r.timing.total_ms)
                if r.timing.first_token_ms is not None:
                    model["_ttft_ms"].append(r.timing.first_token_ms)
            if r.usage is not None and r.status == "ok":
                for key in model["usage"]:
                    model["usage"][key] += getattr(r.usage, key)
            totals["calls"] += 1
            totals[r.status] += 1
            if r.timing is not None:
                totals["retries"] += r.timing.retries

        totals["success_rate"] = round(totals["ok"] / totals["calls"], 4) if totals["calls"] else 0.0
        result = {"total": totals, "models": {}}
        for name, m in by_model.items():
            result["models"][name] = {
                "calls": m["calls"],
                "ok": m["ok"],
                "error": m["error"],
                "rate_limited": m["rate_limited"],
                "retries": m["retries"],
                "usage": m["usage"],
                "timing": _timing_block(m["_total_ms"], m["_ttft_ms"]),
            }
        return result
