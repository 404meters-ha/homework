# PRD：LLM 统一模型调用服务（第一周作业）

| 项目 | 内容 |
|---|---|
| 状态 | Draft v1.1（待评审；v1.1 变更：协议矩阵扩为三种 + 明确 Java 风格适配器结构） |
| 作者 | Analyst（BMAD） |
| 日期 | 2026-08-25 |
| 关联文档 | 架构设计 `architecture.md`（下一阶段）、故事拆分 `stories.md` |

---

## 1. 概述（Introduction）

### 1.1 问题背景

不同 LLM 厂商 / 模型使用不同的 API 协议（鉴权方式、请求体结构、流式事件格式、用量字段均不相同）。业务侧若直接对接多种协议，会产生大量重复且易错的胶水代码。

本作业要求构建一个**统一模型调用服务**：对外暴露一套自有的统一 HTTP 接口，内部通过**适配器模式**（Java 风格对象适配器）封装多种真实存在的 API 协议差异，根据请求中的 `model` 字段动态路由。

### 1.2 训练目标

在一套代码里同时正确处理两种协议的：鉴权、请求体组装、流式 SSE 事件解析、token 用量口径——而不是只会调官方 SDK。

### 1.3 模型与协议选型（三种协议，超出作业最低要求）

作业最低要求两种不同协议；本服务实现**三种**协议适配器，全部挂在同一张路由表下：

| 模型 ID（对外暴露） | 底层协议 | 协议关键差异（本服务必须屏蔽） |
|---|---|---|
| `deepseek-v4-pro` | **OpenAI Responses API**（`POST /v1/responses`） | `Authorization: Bearer`；请求体用 `input`；流式事件如 `response.output_text.delta`；用量 `input_tokens/output_tokens`；结构化约束走 `text.format` |
| `deepseek-v4-flash` | **OpenAI Chat Completions API**（`POST /v1/chat/completions`） | `Authorization: Bearer`；`messages` + `choices[0].message.content`；流式事件 `chat.completion.chunk`（`choices[0].delta.content`）；用量字段名为 `prompt_tokens/completion_tokens`；原生 `response_format` |
| `deepseek-v4-flash-vision-exp`（附加：多模态模型） | **Anthropic Messages API**（`POST /v1/messages`） | `x-api-key` + `anthropic-version` 头；`messages` + 必填 `max_tokens`；流式事件如 `content_block_delta`；用量含 `cache_read/cache_creation` 分类；无原生 `response_format` |

> 各模型的 `base_url`、`api_key`、限流参数均由配置文件提供（key 经环境变量注入），不硬编码。模型 ID 仅是路由键，协议与模型的绑定关系可配置更换（例如再挂一个走 Chat Completions 的模型只需加一行配置）。

---

## 2. 目标与非目标

### 2.1 目标
1. 一个 FastAPI 服务，统一端点调用三种协议（OpenAI Chat Completions / OpenAI Responses / Anthropic Messages）的模型，客户端零感知协议差异。
2. 六大功能全部可验证：统一抽象路由、流式输出、结构化输出、提示词模板版本管理、可观测性（token 分类 + 延迟/TTFT）、韧性（错误码 + 重试 + 限流）。
3. 交付 README（启动指南 + curl 示例）与覆盖全部功能点的验证脚本。

### 2.2 非目标（明确不做）
- 不做用户体系 / 服务间鉴权（作业规模，接口开放）。
- 不做持久化数据库（metrics / 调用明细存内存，模板存文件）。
- 不做多实例部署、分布式限流（单进程语义即可）。
- 不做 Function Calling、多模态、对话状态管理。

---

## 3. 用户与场景（Personas）

| 角色 | 描述 | 核心诉求 |
|---|---|---|
| 开发者（本人） | 通过 HTTP 调用两种模型写上层应用 | 一套请求格式通吃两模型；能流式、能要 JSON |
| 验收人（老师/助教） | 复核作业完成度 | 按 README 启动，跑验证脚本或 curl，逐项看到六大功能证据 |

---

## 4. 功能需求（Functional Requirements）

优先级采用 MoSCoW。每条含验收标准（AC），并标注对应作业要求。

### FR-1 统一抽象层与动态路由（Must）

**内容**
- 统一调用端点：`POST /api/v1/chat`，请求体（pydantic 校验）：

```jsonc
{
  "model": "deepseek-v4-pro",          // 必填，路由键
  "messages": [{"role": "user", "content": "..."}],  // 与 prompt_ref 二选一
  "prompt_ref": {                       // 模板引用，见 FR-4
    "name": "code_reviewer",
    "version": "1.0.0",                 // 或 "latest"
    "variables": {"lang": "python"}
  },
  "stream": false,                      // true 时走 SSE，见 FR-2
  "response_format": {"type": "json_object"},  // 见 FR-3
  "max_tokens": 1024,
  "temperature": 0.7
}
```

- 根据 `model` 查路由表 → 选中对应协议的适配器实例。
- **适配器模式（Java 风格对象适配器）**，四类角色一一对应 Java 习惯用法：

```
① Target（统一目标接口 —— 用 ABC + @abstractmethod 模拟 Java interface）
   ModelAdapter(ABC)
       chat(req: UnifiedChatRequest)        -> UnifiedChatResponse
       chat_stream(req: UnifiedChatRequest) -> AsyncIterator[UnifiedSSEEvent]

② Adaptee（被适配的"协议方言"客户端，每协议一个，只说原生协议）
   ChatCompletionsClient / ResponsesClient / MessagesClient
   职责：原生鉴权头、原生请求体序列化、原生 SSE 解析、原生错误抛出

③ Adapter（适配器 —— implements Target，组合 Adaptee，构造器注入）
   ChatCompletionsAdapter(ModelAdapter) / ResponsesAdapter(ModelAdapter) / MessagesAdapter(ModelAdapter)
       def __init__(self, client: XxxClient, cfg: ModelConfig)  # 组合 + 构造器注入，不继承 Adaptee
       chat():        统一请求 → _to_native() → client.invoke() → _to_unified()
       chat_stream(): 统一请求 → _to_native() → client.invoke_stream() → 逐事件翻译成统一 SSE 事件

④ AdapterRegistry（注册表/工厂，等价 Java 的 Map<Protocol, Supplier<ModelAdapter>>）
   启动时按配置实例化：协议名 → (Adaptee 客户端, Adapter) 绑定；模型路由表 → model → Adapter 实例
```

- 约束（体现"模仿 Java"）：路由层与业务层**只依赖 `ModelAdapter` 抽象**（面向接口编程）；采用**对象适配器（组合）**而非类适配器（多继承），与 Java/Spring 主流一致；Adaptee 不感知统一模型的存在，Adapter 不直接发 HTTP——两层职责严格分离。
- 适配器统一接口（对内）：`chat(unified_request) -> UnifiedResponse` 与 `chat_stream(unified_request) -> AsyncIterator[SSEEvent]`。
- 统一响应（非流式）：

```jsonc
{
  "id": "req-...",
  "model": "deepseek-v4-pro",
  "protocol": "openai-responses",
  "content": "模型回复文本",
  "usage": {"input_tokens": 12, "output_tokens": 34, "cache_read_tokens": 0, "cache_write_tokens": 0},
  "timing": {"total_ms": 812, "first_token_ms": 240, "retries": 0}
}
```

- 模型列表端点 `GET /api/v1/models` 返回可路由模型及协议类型。

**AC**
- AC1.1 用 `deepseek-v4-pro`（Responses）、`deepseek-v4-flash`（Chat Completions）、`deepseek-v4-flash-vision-exp`（Messages）各发一次非流式请求，均返回上述统一结构（字段名、语义完全一致，仅 `protocol` 不同）。
- AC1.2 请求不存在的 model → HTTP 404 + 统一错误体 `ERR_MODEL_NOT_FOUND`（见 FR-6）。
- AC1.3 `messages` 与 `prompt_ref` 都缺 / 都给 → HTTP 422 + `ERR_INVALID_REQUEST`。
- AC1.4 客户端全程不接触 Bearer/x-api-key、`input`/`messages` 等协议私有概念。

### FR-2 流式输出（Must）

**内容**
- `stream=true` 时端点返回 `text/event-stream`（SSE），逐块推送统一事件：
  - `data: {"type":"chunk","request_id":"...","delta":"增量文本"}`
  - `data: {"type":"done","usage":{...},"timing":{含 first_token_ms}}`
  - `data: {"type":"error","error":{统一错误体}}`（流中途出错）
- 三个适配器分别把原生 SSE 事件翻译成统一事件：
  - OpenAI Responses：`response.output_text.delta` 等 → `chunk`
  - Anthropic Messages：`content_block_delta`（`delta.text`）等 → `chunk`
  - OpenAI Chat Completions：`chat.completion.chunk`（`choices[0].delta.content`）等 → `chunk`
- 首 Token 延迟（TTFT）在第一个 `chunk` 到达时打点。

**AC**
- AC2.1 `stream=true` 调三个模型，`curl -N` 可见多个 `data:` 块**分批到达**（非一次性返回），末块为 `done` 且含 usage/timing。
- AC2.2 拼接所有 `chunk.delta` 与同参数非流式调用的 `content` 语义一致。
- AC2.3 流式响应同样计入 metrics（FR-5）。

### FR-3 结构化输出（Must）

**内容**
- 请求带 `response_format: {"type":"json_object"}` 时，服务保证返回 `content` 为**可被 `json.loads` 解析的合法 JSON**。
- 协议侧实现差异由适配器吸收（三种协议三种做法，恰好展示适配器价值）：
  - OpenAI Chat Completions 适配器：原生 `response_format: {"type":"json_object"}` 直传。
  - OpenAI Responses 适配器：映射为该协议的 `text.format` json_object 约束参数。
  - Anthropic Messages 适配器：该协议无原生 `response_format`，适配器通过注入 system 指令（"只输出合法 JSON"）+ 出口强校验实现。
- 服务端出口统一校验：解析失败 → 不把坏 JSON 给客户端，返回 `ERR_INVALID_JSON` 错误（含上游原始文本，便于排查）。

**AC**
- AC3.1 三个模型各发一次结构化请求，响应 `content` 经 `json.loads` 校验通过。
- AC3.2 人为构造必然失败场景（如要求"输出一段散文"的模板 + json_object）时，返回统一错误码而非坏 JSON。

### FR-4 提示词模板版本管理（Must）

**内容**
- 模板文件存储于 `week1/templates/*.json`，每个模板含：`name`、`version`（语义化版本）、`template`（支持 `{{var}}` 占位）、`variables`（声明）、`created_at`。
- 管理 API：
  - `GET  /api/v1/templates` —— 列出全部模板及各版本
  - `GET  /api/v1/templates/{name}/versions/{version}` —— 查单个（version 可为 `latest`）
  - `POST /api/v1/templates` —— 创建模板**新版本**（同名同版本已存在 → 409 `ERR_TEMPLATE_CONFLICT`）
- 调用侧：`prompt_ref` 引用模板，服务端完成 `{{var}}` 变量替换：
  - 缺变量 / 多余变量 → 422 `ERR_TEMPLATE_VARIABLES`
  - 替换后的 messages 进入 FR-1 统一链路

**AC**
- AC4.1 创建模板 v1.0.0 → 以 `prompt_ref` 调用两模型之一，模型收到的完整提示词 = 模板 + 变量替换结果（响应正常且 metrics 中可见该调用）。
- AC4.2 同名模板再 POST 不同内容 → 得到 v1.1.0（或指定新版本号）并存；`version:"1.0.0"` 固定引用旧版、`"latest"` 引用新版，两次调用结果提示词可区分。
- AC4.3 引用不存在的模板 → 404 `ERR_TEMPLATE_NOT_FOUND`；缺变量 → 422。

### FR-5 可观测性（Must）

**内容**
- 每次调用（含流式、失败、被限流）记录一条调用记录：`request_id`、`model`、`protocol`、`stream`、`status`（ok / error / rate_limited）、`usage`（四分类 token）、`timing.total_ms`、`timing.first_token_ms`（TTFT）、`retries`、`error.code`、时间戳。
- Token 分类统一口径（适配器负责映射）：

| 统一字段 | OpenAI Chat Completions 来源 | OpenAI Responses 来源 | Anthropic Messages 来源 |
|---|---|---|---|
| input_tokens | prompt_tokens | input_tokens | input_tokens |
| output_tokens | completion_tokens | output_tokens | output_tokens |
| cache_read_tokens | （无则 0） | （无则 0） | cache_read_input_tokens |
| cache_write_tokens | （无则 0） | （无则 0） | cache_creation_input_tokens |

- 查询 API：
  - `GET /api/v1/metrics` —— 聚合：总调用数、成功率、按模型分组的 token 四分类合计、平均/最大 TTFT 与总延迟、重试总次数、限流拒绝次数
  - `GET /api/v1/calls?limit=50` —— 近期调用明细（倒序）
- 同时输出结构化日志（每次调用一行 JSON，含 request_id）。

**AC**
- AC5.1 跑若干次（含流式、结构化、失败）调用后，`/api/v1/metrics` 的调用次数与之一致，两模型 token 分类均非零且口径正确。
- AC5.2 每条成功调用明细中 `first_token_ms > 0` 且 `≤ total_ms`；非流式调用 TTFT 记录为首个完整响应到达时间。
- AC5.3 一次被限流的请求体现在明细中（status=rate_limited）且计数 +1。

### FR-6 韧性基础（Must）

**内容**
- **统一错误码封装**：所有错误（含上游协议错误）返回统一结构：

```json
{"error": {"code": "ERR_UPSTREAM_TIMEOUT", "message": "人读信息", "request_id": "req-...", "details": {"upstream_status": 504}}}
```

  错误码集合：`ERR_MODEL_NOT_FOUND` / `ERR_INVALID_REQUEST` / `ERR_TEMPLATE_NOT_FOUND` / `ERR_TEMPLATE_VARIABLES` / `ERR_TEMPLATE_CONFLICT` / `ERR_UPSTREAM_AUTH` / `ERR_UPSTREAM_TIMEOUT` / `ERR_UPSTREAM_SERVER` / `ERR_NETWORK` / `ERR_INVALID_JSON` / `ERR_RATE_LIMITED` / `ERR_INTERNAL`。
- **指数退避重试**：仅对可重试错误（网络错误、上游 429/5xx/超时）生效；**最多重试 3 次**（初次 + 至多 3 次重试），退避 1s → 2s → 4s（含抖动，参数可配置）。重试次数计入调用记录与 metrics。流式场景：**首字节到达前**可整请求重试，首字节后出错则发 `error` 事件结束（不重试，避免重复输出）。
- **按模型独立限流**：滑动窗口（默认 20 次/分钟/模型，可配置），超限立即返回 HTTP 429 + `ERR_RATE_LIMITED`，不触达上游，计入 metrics。

**AC**
- AC6.1 把限流阈值配置为 3/分钟后，连发第 4 次请求收到 HTTP 429 + `ERR_RATE_LIMITED`，且另一模型不受影响（独立限流）。
- AC6.2 重试逻辑有单元测试证据（模拟上游先 500 后 200，断言共请求 2 次、`retries=1`、退避间隔符合基数）；真实环境日志中每行调用记录带 `retries` 字段。
- AC6.3 上游 401 被翻译为 `ERR_UPSTREAM_AUTH`（不可重试），不吞协议原始信息（details 保留 upstream_status）。

---

## 5. 非功能需求（NFR）

| # | 需求 |
|---|---|
| NFR-1 | **密钥安全**：真实 key 经环境变量注入（`api_key_env` 引用变量名），不写入仓库文件；日志与错误响应绝不打印 key。 |
| NFR-2 | **可配置**：模型路由表（协议/base_url/key 引用/限流）、重试参数、超时均集中配置，改配置不改代码。 |
| NFR-3 | **实现约束**：不使用 openai / anthropic 官方 SDK，统一用 `httpx` 手写协议适配（训练目标所在）。 |
| NFR-7 | **适配器结构约束**：严格按 Java 对象适配器模式组织代码——`ModelAdapter` 抽象基类（ABC+abstractmethod 模拟 interface）、每协议一个 Adaptee 客户端类、Adapter 组合 Adaptee 且构造器注入、注册表负责"协议→适配器"绑定；业务层只 import 抽象，不 import 具体适配器。 |
| NFR-4 | **环境**：Python 3.14 + FastAPI + uvicorn + httpx + pydantic，依赖最小化。 |
| NFR-5 | **性能**：非流式 P95 端到端延迟较上游直调增加 < 100ms（本地环路边界，日志可核对）。 |
| NFR-6 | **可读性**：模块边界清晰（routers / adapters / core / observability / resilience），README 可让验收人在 5 分钟内跑起来。 |

---

## 6. API 总览（User Interaction 草图）

| 方法 | 路径 | 用途 | FR |
|---|---|---|---|
| POST | `/api/v1/chat` | 统一调用（支持 stream / response_format / prompt_ref） | 1,2,3,4 |
| GET | `/api/v1/models` | 可用模型与协议 | 1 |
| GET/POST | `/api/v1/templates`、`/api/v1/templates/{name}/versions/{v}` | 模板与版本管理 | 4 |
| GET | `/api/v1/metrics` | 聚合可观测数据 | 5 |
| GET | `/api/v1/calls` | 调用明细 | 5 |
| GET | `/healthz` | 健康检查 | — |

---

## 7. 作业验收标准 → 需求追溯矩阵

| 作业验收项 | 对应 FR | 证据形式（交付物中） |
|---|---|---|
| 两个模型调用均可正常工作 | FR-1 | 验证脚本对**三个**模型（三种协议适配器）的响应输出（超出作业最低要求） |
| 流式 | FR-2 | `curl -N` 分块到达的输出 |
| 结构化输出 | FR-3 | 响应 + `json.loads` 校验通过输出 |
| 模板引用 | FR-4 | 创建模板 → 版本引用调用 → 版本区分输出 |
| 可观测数据 | FR-5 | `/api/v1/metrics` JSON（token 分类 + TTFT） |
| 重试与限流 | FR-6 | 单元测试重试证据 + 429 触发输出 |

---

## 8. 假设与约束（Assumptions）

1. 持有可用的 DeepSeek API key，且其对应的 Responses 兼容端点与 Messages 兼容端点均可访问（若实际端点路径/模型名与作业文案有出入，改配置即可适配，不影响架构）。
2. 单进程运行，重启后内存 metrics 清零、模板文件保留。
3. 网络需代理时由环境变量 `HTTPS_PROXY` 提供（本机已有 7897 代理）。

## 9. 开放问题（Open Questions，带默认解）

| # | 问题 | 默认解（架构阶段生效，可推翻） |
|---|---|---|
| Q1 | 流式首字节后上游断连怎么办？ | 不重试，向客户端发 `error` 事件（PRD 6/FR-6 已定） |
| Q2 | "最多3次"是总次数还是重试次数？ | 按"最多重试 3 次"理解（初次+3 重试），PRD 已明确 |
| Q3 | 模板变量语法？ | `{{var}}`（Jinja 风格子集，仅变量替换，不引入模板引擎） |

---

*评审通过后进入 Architect 阶段，产出 `architecture.md`。*
