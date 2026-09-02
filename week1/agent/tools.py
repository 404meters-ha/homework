"""两个示例工具：get_weather（模拟数据）与 run_python（最小沙箱）。

handler 只在本模块内定义，注册进 ToolRuntime 后不再对外暴露；
模型可见的只有 ToolSpec 里的描述与参数 schema。
"""

from __future__ import annotations

from . import sandbox_runner
from .schema import ToolError
from .tool_runtime import ToolRuntime, ToolSpec

# 模拟天气库（演示用静态数据）
_WEATHER_DB: dict[str, dict] = {
    "北京": {"condition": "晴", "low_c": 11, "high_c": 23, "wind": "西北风 3 级", "humidity": "38%"},
    "上海": {"condition": "多云", "low_c": 18, "high_c": 26, "wind": "东风 2 级", "humidity": "62%"},
    "广州": {"condition": "雷阵雨", "low_c": 24, "high_c": 31, "wind": "南风 2 级", "humidity": "83%"},
    "深圳": {"condition": "阵雨转多云", "low_c": 25, "high_c": 30, "wind": "东南风 3 级", "humidity": "78%"},
    "杭州": {"condition": "晴转多云", "low_c": 17, "high_c": 27, "wind": "东北风 2 级", "humidity": "55%"},
    "成都": {"condition": "阴", "low_c": 16, "high_c": 22, "wind": "微风", "humidity": "74%"},
}


def _get_weather(arguments: dict) -> dict:
    city = str(arguments.get("city", "")).strip()
    if not city:
        raise ToolError("city 不能为空", "INVALID_ARGUMENTS")
    date = str(arguments.get("date") or "今天")
    base = _WEATHER_DB.get(city)
    if base is None:
        raise ToolError(
            f"模拟天气库中没有城市 {city!r}（仅支持: {', '.join(_WEATHER_DB)}）",
            "CITY_NOT_FOUND",
        )
    return {"city": city, "date": date, **base, "source": "mock（演示数据）"}


def _run_python(arguments: dict) -> dict:
    code = arguments.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ToolError("code 必须为非空字符串", "INVALID_ARGUMENTS")
    try:
        timeout = float(arguments.get("timeout") or sandbox_runner.DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        raise ToolError("timeout 必须是数字", "INVALID_ARGUMENTS") from None
    outcome = sandbox_runner.run_code(code, timeout_seconds=timeout)
    return {
        "stdout": outcome.stdout,
        "value": outcome.value_repr,
        "duration_ms": round(outcome.duration_ms, 1),
    }


def build_default_runtime() -> ToolRuntime:
    """构建带两个示例工具的 ToolRuntime。"""
    runtime = ToolRuntime()
    runtime.register(
        ToolSpec(
            name="get_weather",
            description="查询指定城市的天气（模拟数据）。",
            parameters={
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，例如：北京"},
                    "date": {"type": "string", "description": "查询日期，默认今天"},
                },
                "required": ["city"],
            },
        ),
        handler=_get_weather,
    )
    runtime.register(
        ToolSpec(
            name="run_python",
            description=(
                "在最小沙箱中执行一段 Python 代码，返回 stdout 与最后一个表达式的值。"
                "可用于日期时间计算、数学计算等（可 import datetime/math/json 等白名单模块）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "要执行的 Python 代码，换行需转义为 \\n"},
                    "timeout": {"type": "number", "description": "超时秒数，默认 5"},
                },
                "required": ["code"],
            },
        ),
        handler=_run_python,
    )
    return runtime
