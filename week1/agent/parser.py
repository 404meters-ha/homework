"""从模型输出文本中解析 tool_call JSON。

协议约定：模型输出形如
    {"type": "tool_call", "name": "...", "arguments": {...}}
解析用 json.JSONDecoder.raw_decode 做平衡括号扫描，
因此 arguments 里的嵌套对象/字符串转义都能正确处理。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .schema import ToolCall

_DECODER = json.JSONDecoder()
_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\n?|```")


@dataclass
class ParsedReply:
    """一轮模型回复的解析结果。"""

    visible_text: str = ""  # 去掉 tool_call JSON 后的模型文本
    tool_calls: list[ToolCall] = field(default_factory=list)


def parse_reply(text: str) -> ParsedReply:
    """扫描文本中所有 type=tool_call 的 JSON 对象并提取。"""
    calls: list[ToolCall] = []
    spans: list[tuple[int, int]] = []

    i = 0
    while i < len(text):
        brace = text.find("{", i)
        if brace == -1:
            break
        try:
            obj, end = _DECODER.raw_decode(text, brace)
        except json.JSONDecodeError:
            i = brace + 1
            continue
        if (
            isinstance(obj, dict)
            and obj.get("type") == "tool_call"
            and isinstance(obj.get("name"), str)
        ):
            arguments = obj.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            calls.append(ToolCall(name=obj["name"], arguments=arguments))
            spans.append((brace, end))
            i = end
        else:
            i = brace + 1

    return ParsedReply(visible_text=_strip(text, spans, bool(calls)), tool_calls=calls)


def _strip(text: str, spans: list[tuple[int, int]], has_calls: bool) -> str:
    """去掉已解析的 JSON 片段；有调用时顺手清掉残留的 Markdown 代码围栏。"""
    parts, last = [], 0
    for start, end in spans:
        parts.append(text[last:start])
        last = end
    parts.append(text[last:])
    cleaned = "".join(parts)
    if has_calls:
        cleaned = _FENCE_RE.sub("", cleaned)
    return cleaned.strip()
