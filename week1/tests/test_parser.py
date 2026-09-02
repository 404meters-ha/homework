"""parser.parse_reply 的解析行为测试。"""

import json

from agent.parser import parse_reply


def test_plain_text_has_no_tool_call():
    parsed = parse_reply("今天北京晴，最高 23 度。")
    assert parsed.tool_calls == []
    assert parsed.visible_text == "今天北京晴，最高 23 度。"


def test_extract_single_call():
    text = '让我查一下天气 {"type": "tool_call", "name": "get_weather", "arguments": {"city": "北京"}}'
    parsed = parse_reply(text)
    assert len(parsed.tool_calls) == 1
    call = parsed.tool_calls[0]
    assert call.name == "get_weather"
    assert call.arguments == {"city": "北京"}
    assert call.tool_call_id.startswith("call_")
    assert "tool_call" not in parsed.visible_text


def test_extract_call_inside_code_fence():
    text = (
        "```json\n"
        '{"type": "tool_call", "name": "get_weather", "arguments": {"city": "上海"}}\n'
        "```\n"
    )
    parsed = parse_reply(text)
    assert parsed.tool_calls[0].name == "get_weather"
    assert "```" not in parsed.visible_text


def test_arguments_with_nested_braces_and_newlines():
    code = "for i in range(2):\n    print({\"a\": i})\nsum(range(3))"
    text = json.dumps({"type": "tool_call", "name": "run_python", "arguments": {"code": code}})
    parsed = parse_reply(f"我来算一下 {text}")
    call = parsed.tool_calls[0]
    assert call.name == "run_python"
    assert call.arguments["code"] == code


def test_multiple_calls():
    text = (
        '{"type": "tool_call", "name": "get_weather", "arguments": {"city": "北京"}}\n'
        '{"type": "tool_call", "name": "get_weather", "arguments": {"city": "上海"}}'
    )
    parsed = parse_reply(text)
    assert [c.arguments["city"] for c in parsed.tool_calls] == ["北京", "上海"]
    assert len({c.tool_call_id for c in parsed.tool_calls}) == 2


def test_non_tool_call_json_is_ignored():
    text = '计算结果 {"type": "note", "value": 42} 完毕'
    parsed = parse_reply(text)
    assert parsed.tool_calls == []


def test_malformed_json_is_skipped():
    text = '{"type": "tool_call", "name": "get_weather", "arguments": {"city": "北京"}} 后面是坏 JSON {oops'
    parsed = parse_reply(text)
    assert len(parsed.tool_calls) == 1
    assert "{" not in parsed.visible_text or "oops" in parsed.visible_text
