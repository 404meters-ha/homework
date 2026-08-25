"""调用明细记录：内存 deque（作业规模，重启清零，PRD FR-5）。"""
from __future__ import annotations

from collections import deque
from typing import Iterable

from ..schemas import CallRecord


class CallRecorder:
    def __init__(self, maxlen: int = 1000) -> None:
        self._records: deque[CallRecord] = deque(maxlen=maxlen)

    def append(self, record: CallRecord) -> None:
        self._records.append(record)

    def recent(self, limit: int = 50) -> list[CallRecord]:
        """最近 limit 条，倒序（最新在前）。"""
        records = list(self._records)
        return records[-limit:][::-1] if limit else records[::-1]

    def snapshot(self) -> Iterable[CallRecord]:
        return list(self._records)
