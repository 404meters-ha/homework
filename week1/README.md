# Week 1：基于 DeepSeek API 的最小 Agent Loop + Tool Runtime

一个可直接运行的 Python 演示，展示 LLM Agent 的完整闭环：

```
用户输入 → LLM 决策 → 解析 tool_call JSON → ToolRuntime 执行
        → ToolResult 回填 Context → 下一轮 LLM → 最终回答
```

## 目录结构

```
week1/
├── main.py                  # 入口：python main.py
├── requirements.txt         # 依赖（openai>=2,<3）
├── conftest.py              # 让 pytest 能导入 agent 包
├── agent/
│   ├── schema.py            # ToolCall / ToolResult 数据类 + 内部消息结构
│   ├── parser.py            # 从模型文本解析 {"type":"tool_call",...} JSON
│   ├── llm.py               # DeepSeek 客户端（OpenAI SDK 兼容、stream=True）
│   ├── tool_runtime.py      # ToolRuntime：注册表 handlers + 统一执行入口
│   ├── tools.py             # 示例工具：get_weather / run_python
│   ├── sandbox_runner.py    # 最小 Python 沙箱（白名单 + AST 审计 + 线程超时）
│   └── loop.py              # AgentLoop 主循环 + agent_loop() 便捷函数
└── tests/                   # 30 个测试（FakeLLM，不联网）
```

## 依赖与环境

```bash
pip install -r requirements.txt        # 仅需 openai（≥2,<3）
```

设置 API Key（[DeepSeek 开放平台](https://platform.deepseek.com) 申请）：

```bash
# PowerShell
$env:DEEPSEEK_API_KEY = "sk-..."
# bash
export DEEPSEEK_API_KEY=sk-...
```

可选环境变量：`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）。

> 版本说明：暂不使用 `openai>=3`。其 httpx2/httpcore2 传输层在
> Windows + Python 3.14 下多次流式请求后退出会报 asyncgen 关闭错误，
> 已实测并用 2.x 稳定版规避。

## 运行

```bash
cd week1
python main.py                          # 内置示例：今天星期几？北京什么天气？
python main.py 上海明天的天气怎么样        # 自定义问题
```

示例问题演示了两步工具链：模型先调 `run_python` 实际计算日期
（不靠记忆猜"今天星期几"），再调 `get_weather` 查询北京天气，最后汇总回答。

### 真实运行输出（deepseek-v4-flash，stream=True）

```text
[agent_start] 任务: 今天星期几？北京什么天气？
[loop_step] 第 1/8 轮
[assistant_stream] 好的，我先确认今天的日期，然后查询北京的天气。

{"type": "tool_call", "name": "run_python", "arguments": {"code": "import datetime\nprint(datetime.date.today().strftime('%Y-%m-%d %A'))"}}
[message_end] 输出 164 字符, tool_call x 1
[tool_start] run_python arguments={"code": "import datetime\nprint(datetime.date.today().strftime('%Y-%m-%d %A'))"} tool_call_id=call_a16ff196d25d
[tool_end] run_python status=success error_code=None 0.7ms
[loop_step] 第 2/8 轮
[assistant_stream] 今天是2026年9月2日，星期三。接下来查询北京今天的天气。
{"type": "tool_call", "name": "get_weather", "arguments": {"city": "北京", "date": "2026-09-02"}}
[message_end] 输出 126 字符, tool_call x 1
[tool_start] get_weather arguments={"city": "北京", "date": "2026-09-02"} tool_call_id=call_291f95998058
[tool_end] get_weather status=success error_code=None 0.0ms
[loop_step] 第 3/8 轮
[assistant_stream] 今天是 **星期三**（2026年9月2日），北京天气如下：

- **天气**：晴
- **温度**：11℃ ~ 23℃
- **风向**：西北风 3 级
- **湿度**：38%

昼夜温差较大，建议根据气温适当增减衣物。
[message_end] 输出 113 字符, tool_call x 0
[agent_end] 共 7 条上下文消息

============================================================
用户: 今天星期几？北京什么天气？
最终答案: 今天是 **星期三**（2026年9月2日），北京天气如下：

- **天气**：晴
- **温度**：11℃ ~ 23℃
- **风向**：西北风 3 级
- **湿度**：38%

昼夜温差较大，建议根据气温适当增减衣物。
运行时长: 3.70s
```

## 测试

```bash
python -m pytest week1/tests        # 在仓库根目录执行；不联网、不消耗 token
```

覆盖：tool_call JSON 解析（围栏/嵌套括号/多调用/坏 JSON）、沙箱
（stdout 捕获、末表达式取值、import 白名单、dunder 逃逸拦截、超时）、
ToolRuntime（成功/未知工具/缺参/错误码）、AgentLoop 闭环
（tool_call_id 关联、结果回填格式、事件顺序、max_steps 保护）。

## 设计要点

| 要求 | 实现位置 |
| --- | --- |
| OpenAI SDK 兼容调用 + `stream=True` + 关闭思考 | `agent/llm.py`（`extra_body={"thinking": {"type": "disabled"}}`） |
| 内部消息结构（用户/助手/工具结果，助手含文本块或 toolCall 块） | `agent/schema.py` |
| `ToolCall`/`ToolResult` 数据类，`tool_call_id` 关联 | `agent/schema.py` |
| ToolRuntime：`handlers` 注册表 + 结构化结果（status/error_code/data） | `agent/tool_runtime.py` |
| AgentLoop 主循环 + tool_call JSON 解析 + 结果回填 | `agent/loop.py`、`agent/parser.py` |
| `get_weather` 模拟查询 / `run_python` 最小沙箱 | `agent/tools.py`、`agent/sandbox_runner.py` |
| 流式输出 + verbose 事件（`[agent_start]`/`[assistant_stream]`/`[tool_start]`/`[tool_end]`/`[message_end]`…） | `agent/loop.py` |

**禁止事项的落实：**

- 模型只能通过系统提示词里的 `tool_specs()` 看到工具描述与参数 schema，
  handler 实现永远不出 `ToolRuntime`（`tests/test_tool_runtime.py` 有断言）；
- 所有执行都经 `runtime.execute(call)` 统一入口，`AgentLoop` 中没有任何
  按工具名分发的 if/else；
- 工具结果消息（`ToolResultMessage`）始终携带 `tool_call_id` 回填上下文，
  模型下一轮收到的 `tool_result` JSON 中可核对关联关系。

**沙箱边界（重要）**：`sandbox_runner` 是教学演示级别的"最小沙箱"——
内置函数白名单、import AST 白名单 + 危险模块运行时黑名单、dunder 属性
拦截、守护线程超时。它不能对抗恶意代码（无线程强杀、无内存/CPU 限制），
生产环境请使用容器或进程级隔离。
