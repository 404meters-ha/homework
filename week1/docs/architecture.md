# 架构设计：LLM 统一模型调用服务（第一周作业）

| 项目 | 内容 |
|---|---|
| 状态 | Draft v1.0（基于 PRD v1.1） |
| 关联 | `prd.md`（需求来源） |
| 技术栈 | Python 3.14 + FastAPI + uvicorn + httpx + pydantic（不使用 openai/anthropic SDK） |

---

## 1. 高层架构

```
                          ┌─────────────────────────────────────────────────┐
   curl / verify.py       │                  FastAPI 应用                    │
 ─────────────────────►   │                                                 │
                          │  api/ (路由层)        schemas.py (统一模型)       │
                          │    POST /api/v1/chat ──► core/orchestrator      │
                          │                          │  ① 模板解析            │
                          │                          │  ② 限流检查(429)       │
                          │                          │  ③ 重试包装(指数退避)   │
                          │                          ▼                      │
                          │                 AdapterRegistry                 │
                          │        (model → protocol → ModelAdapter)        │
                          │            │              │             │      │
                          │   ResponsesAdapter  MessagesAdapter  ChatCompl.│
                          │      (Adapter)        (Adapter)      Adapter   │
                          │            │              │             │      │
                          │   ResponsesClient    MessagesClient  ChatCompl. │
                          │      (Adaptee)        (Adaptee)      Client    │
                          │            └──────┬───────┴─────────────┘      │
                          └───────────────────┼─────────────────────────────┘
                                              │ httpx (HTTPS)
                                  ┌───────────┼─────────────┐
                                  ▼           ▼             ▼
                            OpenAI Resp.  Anthropic Msgs  OpenAI Chat
                              endpoint      endpoint      Completions
```

横切组件：`observability/`（调用记录 + 聚合指标）、`errors.py`（统一错误码）、`config.py`（配置装配）。

## 2. 目录结构

```
week1/
├── docs/                      # prd / architecture / stories
├── app/
│   ├── main.py                # FastAPI 入口；组装 registry（唯一 import 具体适配器的地方）
│   ├── config.py              # config.yaml + .env 加载 → ModelConfig / AppConfig
│   ├── config.yaml            # 模型路由表、限流、重试、超时参数
│   ├── schemas.py             # 统一 pydantic 模型（见 §4）
│   ├── errors.py              # 错误码枚举、ServiceError、全局异常处理器
│   ├── adapters/
│   │   ├── __init__.py        # AdapterRegistry（协议→Adapter 注册）
│   │   ├── base.py            # ModelAdapter(ABC) —— Target
│   │   ├── responses.py       # ResponsesClient + ResponsesAdapter
│   │   ├── messages.py        # MessagesClient + MessagesAdapter
│   │   └── chat_completions.py# ChatCompletionsClient + ChatCompletionsAdapter
│   ├── core/
│   │   ├── orchestrator.py    # /chat 编排：模板→限流→重试→适配器→记录
│   │   ├── templates.py       # 模板文件读写、版本管理、{{var}} 替换
│   │   ├── ratelimit.py       # 滑动窗口限流器（per model）
│   │   └── retry.py           # RetryPolicy：指数退避 + 抖动
│   ├── observability/
│   │   ├── recorder.py        # CallRecord 内存存储
│   │   └── metrics.py         # 聚合统计（P95 用最近 N 条近似）
│   └── api/
│       ├── chat.py            # POST /api/v1/chat（含 SSE StreamingResponse）
│       ├── models.py          # GET /api/v1/models
│       ├── templates.py       # 模板管理 API
│       └── observability.py   # GET /api/v1/metrics、/api/v1/calls
├── templates/                 # 提示词模板 JSON（种子示例随仓库提交）
├── tests/                     # pytest：转换矩阵、重试、限流、模板、SSE 解析
├── scripts/verify.py          # 端到端验证脚本（六大功能证据输出）
├── .env.example / .env        # 真实 key（.env 已 gitignore）
├── requirements.txt
└── README.md
```

## 3. 核心类设计（Java 风格对象适配器）

```mermaid
classDiagram
    class ModelAdapter {
        <<abstract>>
        +chat(req) UnifiedChatResponse
        +chat_stream(req) AsyncIterator~UnifiedSSEEvent~
        +protocol_name String
    }
    class ResponsesAdapter
    class MessagesAdapter
    class ChatCompletionsAdapter
    class ResponsesClient {
        +invoke(native_req) NativeResponse
        +invoke_stream(native_req) AsyncIterator~NativeEvent~
    }
    class MessagesClient
    class ChatCompletionsClient
    class AdapterRegistry {
        -adapters~str,ModelAdapter~
        +register(model_id, adapter)
        +get(model_id) ModelAdapter
    }
    class Orchestrator {
        -registry
        -rateLimiter
        -retryPolicy
        +handle(req) UnifiedChatResponse
        +handle_stream(req) AsyncIterator~UnifiedSSEEvent~
    }
    ModelAdapter <|-- ResponsesAdapter
    ModelAdapter <|-- MessagesAdapter
    ModelAdapter <|-- ChatCompletionsAdapter
    ResponsesAdapter o-- ResponsesClient : 构造器注入
    MessagesAdapter o-- MessagesClient : 构造器注入
    ChatCompletionsAdapter o-- ChatCompletionsClient : 构造器注入
    Orchestrator ..> ModelAdapter : 只依赖抽象
    Orchestrator ..> AdapterRegistry
```

**职责边界（严格分离，模仿 Java）**

| 角色 | 职责 | 禁止 |
|---|---|---|
| `ModelAdapter`（Target, ABC） | 定义统一契约；`@abstractmethod` 强制子类实现 | — |
| `XxxClient`（Adaptee） | 原生鉴权头、原生 URL、原生请求序列化、原生 SSE 解析（产出**原生事件对象**）、原生 HTTP 错误 → `UpstreamError` | 不知道统一模型存在；不做翻译 |
| `XxxAdapter`（Adapter） | `_to_native()` / `_to_unified()` / `_translate_stream_event()` 双向翻译；结构化输出的协议策略 | 不直接发 HTTP |
| `AdapterRegistry` | 启动时按 config 绑定 `model_id → Adapter 实例` | — |
| `Orchestrator` | 编排横切关注点（模板/限流/重试/记录），**只 import `ModelAdapter` 抽象** | import 具体适配器 |

> 依赖注入带来直接测试收益：`XxxClient` 构造器接受 `httpx.AsyncClient`（或 transport），单测注入 `httpx.MockTransport` 即可离线验证三协议全部转换逻辑与重试语义。

## 4. 统一数据模型（schemas.py）

```python
UnifiedChatRequest:   model, messages|prompt_ref, stream=False, response_format?,
                      max_tokens?(默认取配置), temperature?
UnifiedChatResponse:  id(request_id), model, protocol, content, usage, timing
Usage:                input_tokens, output_tokens, cache_read_tokens, cache_write_tokens
Timing:               total_ms, first_token_ms(TTFT), retries
UnifiedSSEEvent:      {type: chunk|done|error, request_id, delta?, usage?, timing?, error?}
PromptRef:            name, version|latest, variables
CallRecord:           request_id, model, protocol, stream, status, usage, timing,
                      error_code?, ts
```

## 5. 协议转换矩阵（适配器的全部翻译职责）

### 5.1 请求转换（统一 → 原生）

| 统一字段 | Chat Completions | Responses | Messages |
|---|---|---|---|
| messages | `messages[]` 原样 | `input[]`（content→`[{type:"input_text",text}]`；system 角色转顶层 `instructions`*） | `messages[]` 原样；system 角色提为顶层 `system` |
| max_tokens | `max_tokens` | `max_output_tokens` | `max_tokens`（**协议必填**，统一层缺省用配置默认值） |
| temperature | 直传 | 直传 | 直传 |
| stream | `stream`+`stream_options:{include_usage:true}` | `stream` | `stream` |
| response_format json_object | `response_format` 原生直传 | `text.format={type:json_object}` | **注入 system 指令**（见 5.4） |
| 鉴权 | `Authorization: Bearer` | `Authorization: Bearer` | `x-api-key` + `anthropic-version: 2023-06-01` |

*Responses 的 system 处理：`instructions` 字段或 role=system 的 input 项，架构取 `instructions`（更贴近协议惯例）。

### 5.2 非流式响应转换（原生 → 统一）

| 统一字段 | Chat Completions | Responses | Messages |
|---|---|---|---|
| content | `choices[0].message.content` | 拼接 `output[].content[].text`（type=output_text） | 拼接 `content[].text`（type=text） |
| usage.input_tokens | `usage.prompt_tokens` | `usage.input_tokens` | `usage.input_tokens` |
| usage.output_tokens | `usage.completion_tokens` | `usage.output_tokens` | `usage.output_tokens` |
| cache_read/write | 0 | 0 | `cache_read_input_tokens` / `cache_creation_input_tokens` |

### 5.3 流式事件翻译（原生 SSE → 统一事件）

| 统一事件 | Chat Completions | Responses | Messages |
|---|---|---|---|
| chunk | `chat.completion.chunk` → `choices[0].delta.content` | `response.output_text.delta` → `delta` | `content_block_delta` → `delta.text` |
| done | 末 chunk（含 usage，靠 include_usage）| `response.completed`（含完整 usage）| `message_delta`+`message_stop`（usage 在 message_start/message_delta 中分两段，**累加合并**）|
| error | 流中断/`data:[DONE]` 前异常 | 同左 | `error` 事件 / `overloaded_error` |

> 解析差异：OpenAI 系只有 `data:` 行（JSON 内含 type）；Anthropic 是 `event:`+`data:` 成对——`XxxClient` 各自封装 `parse_sse_line()`，适配器只见原生事件对象。首个 `chunk` 到达时打 TTFT 点。

### 5.4 结构化输出策略

| 协议 | 策略 |
|---|---|
| Chat Completions | 原生 `response_format` 直传 |
| Responses | 映射为 `text.format` |
| Messages | system 追加指令："只输出一个合法 JSON 对象，不要任何其他文本或代码块标记"；出口强校验 |

出口统一兜底：`response_format` 请求 → `json.loads(content)` 失败 → `ERR_INVALID_JSON`（details 保留原始文本前 500 字符）。

### 5.5 上游错误映射（XxxClient 抛 `UpstreamError(status, body)` → errors.py 翻译）

| 上游情况 | 统一错误码 | 本服务 HTTP | 可重试 |
|---|---|---|---|
| 401/403 | `ERR_UPSTREAM_AUTH` | 502 | 否 |
| 400/404/422 | `ERR_UPSTREAM_REQUEST` | 502 | 否 |
| 上游 429 | `ERR_UPSTREAM_RATE_LIMITED` | 502 | **是** |
| 5xx | `ERR_UPSTREAM_SERVER` | 502 | **是** |
| 读超时 | `ERR_UPSTREAM_TIMEOUT` | 504 | **是** |
| 连接失败 | `ERR_NETWORK` | 502 | **是** |

（`ERR_UPSTREAM_REQUEST` / `ERR_UPSTREAM_RATE_LIMITED` 是 PRD 错误码集的架构细化，语义不变。）

## 6. 编排流程（core/orchestrator.py）

### 6.1 非流式

```
handle(req):
  1. registry.get(model)            → 失败: 404 ERR_MODEL_NOT_FOUND（记录 status=error）
  2. messages ||= templates.render(prompt_ref)   → 404/422 模板错误
  3. rateLimiter.acquire(model)     → 失败: 429 ERR_RATE_LIMITED（记录 status=rate_limited，不触上游）
  4. t0=now; retryPolicy.wrap(adapter.chat):
       可重试错误 → sleep(1s,2s,4s + jitter) 重试，最多 3 次重试
       彻底失败 → 统一错误体（记录 retries=N, status=error）
  5. response_format? → json.loads 强校验 → 失败 ERR_INVALID_JSON
  6. recorder.append(CallRecord{usage, timing{total_ms, first_token_ms=响应到达, retries}}) → 返回
```

### 6.2 流式（StreamingResponse + async generator）

```
handle_stream(req): 步骤 1-3 同上
  4. t0=now; 首次成功拿到适配器事件迭代器（未产出任何 chunk 前可整体重试；产出后出错→yield error 事件终止，不重试）
  5. 逐事件翻译转发：首个 chunk → first_token_ms 打点；done 事件补 usage/timing
  6. 结束后 recorder.append(...)
```

## 7. 横切组件

- **ratelimit.py**：滑动窗口（deque[timestamp]），per model 独立实例，窗口/阈值来自 config；线程安全用 asyncio 单线程语义 + 锁保护。
- **retry.py**：`RetryPolicy(max_retries=3, base_delay_ms=1000, jitter=0.3)`；`is_retryable(error_code)` 查 §5.5 表。
- **recorder.py / metrics.py**：内存 `deque(maxlen=1000)`；聚合按 model 分组产出 PRD §5 全部指标；P95 用排序取分位。
- **templates.py**：`templates/{name}.json`（一个模板一文件，内含 `versions[]`）；写入加锁；替换用 `{{var}}` 正则，声明集与传入集必须相等（双向校验）。
- **日志**：标准库 logging + JSON formatter，每行含 `request_id/model/protocol/retries/duration_ms`；key 一律脱敏。

## 8. 配置

`app/config.yaml`（提交仓库，不含密钥）：

```yaml
models:
  deepseek-v4-pro:
    protocol: openai-responses
    base_url: https://api.example.com/v1     # 按实际端点改
    api_key_env: DEEPSEEK_PRO_API_KEY
    default_max_tokens: 1024
    rate_limit: {limit: 20, window_seconds: 60}
  deepseek-v4-flash:
    protocol: anthropic-messages
    base_url: https://api.example.com
    api_key_env: DEEPSEEK_FLASH_API_KEY
    default_max_tokens: 1024
    rate_limit: {limit: 20, window_seconds: 60}
  deepseek-chat:
    protocol: openai-chat-completions
    base_url: https://api.example.com/v1
    api_key_env: DEEPSEEK_CHAT_API_KEY
    default_max_tokens: 1024
    rate_limit: {limit: 20, window_seconds: 60}
retry: {max_retries: 3, base_delay_ms: 1000}
http: {timeout_seconds: 120}
server: {host: 127.0.0.1, port: 8000}
```

`.env.example`：三个 `*_API_KEY=` 占位 + 可选 `HTTPS_PROXY=`。加载顺序：config.yaml → 环境变量覆盖（`.env` 由 python-dotenv 读入）。

> 验证模式：`CONFIG=verify` 时读 `config.verify.yaml`（仅 `rate_limit.limit=3` 不同），供限流验收触发 429，不影响日常配置。

## 9. 验证与测试策略

| 层 | 手段 | 覆盖 |
|---|---|---|
| 单元测试（pytest） | `httpx.MockTransport` 注入 Adaptee | 三协议请求/响应/SSE 转换矩阵；json_object 校验；先 500 后 200 重试断言（次数+退避间隔）；限流窗口翻转 |
| 端到端 | `scripts/verify.py` 对运行中服务发请求 | PRD §7 追溯矩阵六大项，逐项打印 PASS/FAIL + 证据摘要 |
| 人工 | README curl 示例 | 验收人 5 分钟路径 |

`verify.py` 关键点：用真实 key 直连上游（无 key 的项标记 SKIP 并提示）；限流项要求以 `CONFIG=verify` 启动；重试项读 `/api/v1/calls` 的 `retries` 字段 + 单测输出作为证据。

## 10. 故事拆分映射（供 stories.md）

S1 骨架（config/schemas/errors/main + /models）→ S2 ChatCompletions 适配器全链路 → S3 Responses 适配器 → S4 Messages 适配器 → S5 SSE 流式 → S6 结构化输出 → S7 模板管理 → S8 可观测 → S9 限流+重试 → S10 README+verify.py+验收证据。

---

*评审通过后进入 SM 阶段，产出 `stories.md`。*
