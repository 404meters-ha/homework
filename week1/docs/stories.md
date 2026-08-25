# 故事拆分：LLM 统一模型调用服务（第一周作业）

| 项目 | 内容 |
|---|---|
| 状态 | Draft v1.0（基于 PRD v1.1 + architecture.md） |
| 开发顺序 | S1 → S10 顺序执行，每个故事完成即满足自身验收标准（可独立验证） |

通用约定：所有用户故事的主角为**开发者（服务调用方）**；"六类证据"指 PRD §7 追溯矩阵要求的验收产物。

---

## S1 服务骨架与配置装配

**As a** 开发者，**I want** 一个能启动的 FastAPI 骨架（配置加载、统一错误处理器、`/healthz`、`/api/v1/models`），**so that** 后续所有能力有统一挂载点。

- [ ] `app/config.py` 读取 `config.yaml` + 环境变量，产出类型化 `AppConfig`；缺 key 时启动告警但不崩溃（调用时才报 `ERR_UPSTREAM_AUTH`）
- [ ] `app/schemas.py` 统一模型全部定义（architecture §4）
- [ ] `app/errors.py` 错误码枚举 + `ServiceError(code, http_status, message, details)` + FastAPI 全局异常处理器输出统一错误体
- [ ] `app/main.py` 装配：registry 占位、路由注册、JSON 日志
- [ ] `requirements.txt`；密钥不入仓库（经环境变量注入）
- [ ] `GET /healthz` → `{"status":"ok"}`；`GET /api/v1/models` 返回三模型（含 protocol）

**验收**：`uvicorn app.main:app` 启动无错；两端点 curl 正常；错误路径（如 GET /api/v1/notexist）返回统一错误体。

## S2 Chat Completions 适配器（非流式全链路）

**As a** 开发者，**I want** Chat Completions 协议的 `/api/v1/chat` 非流式链路打通，**so that** 验证 Target/Adaptee/Adapter 三层结构可用。

- [ ] `adapters/base.py`：`ModelAdapter(ABC)` + `chat()` / `chat_stream()` 抽象方法
- [ ] `adapters/chat_completions.py`：`ChatCompletionsClient`（Bearer 头、原生请求/响应/SSE 解析、`UpstreamError`）+ `ChatCompletionsAdapter`（§5.1/5.2 转换，usage 用 prompt/completion_tokens）
- [ ] `adapters/__init__.py`：`AdapterRegistry`；`main.py` 按配置绑定（测试模型 `chat-model`；真实路由由 `deepseek-v4-flash` 挂载）
- [ ] `core/orchestrator.py`：最小编排（路由→适配器→组装 timing），暂无重试限流
- [ ] `api/chat.py`：`POST /api/v1/chat` 非流式分支
- [ ] 单测：`MockTransport` 断言原生请求体组装与响应转换（architecture §5.1/5.2 两矩阵该列全项）

**验收**：MockTransport 单测全绿（该适配器由 `deepseek-v4-flash` 挂载真实路由，见 `config.yaml`）；`model=xxx` 不存在返回 404 `ERR_MODEL_NOT_FOUND`。

## S3 Responses 适配器（非流式）

**As a** 开发者，**I want** `model=deepseek-v4-pro` 打通，**so that** 第二种协议（Responses）接入同一抽象。

- [ ] `adapters/responses.py`：`ResponsesClient` + `ResponsesAdapter`
- [ ] 转换要点：`input[]` 结构、system→`instructions`、`max_output_tokens`、content 从 `output[].content[].text` 拼接、usage 直取
- [ ] registry 绑定 `deepseek-v4-pro`
- [ ] 单测覆盖 §5.1/5.2 矩阵 Responses 列全项

**验收**：真实 key 调 `deepseek-v4-pro` 返回与 S2 同构的统一响应（仅 protocol 不同）。

## S4 Messages 适配器（非流式）

**As a** 开发者，**I want** `model=deepseek-v4-flash` 打通，**so that** 第三种协议（Anthropic，鉴权与体系完全不同）接入。

- [ ] `adapters/messages.py`：`MessagesClient`（`x-api-key`+`anthropic-version` 头、`event:`+`data:` 成对 SSE 解析）+ `MessagesAdapter`
- [ ] 转换要点：system 提顶层、`max_tokens` 必填（缺省取配置）、content 从 `content[].text` 拼接、usage 四分类（cache_read/cache_write）
- [ ] registry 绑定 `deepseek-v4-flash`
- [ ] 单测覆盖 §5.2 矩阵 Messages 列全项（含 cache 字段映射）

**验收**：三模型 curl 均通（`deepseek-v4-pro`（Responses）/ `deepseek-v4-flash`（Chat Completions）/ `deepseek-v4-flash-vision-exp`（Messages），作业"两个模型"要求 + 附加第三模型）；统一 usage 口径在三种协议下字段一致。

## S5 流式输出（SSE）

**As a** 开发者，**I want** `stream=true` 时三模型都能以统一 SSE 事件流式返回，**so that** 上层可以做打字机交互且不感知协议。

- [ ] `XxxClient.invoke_stream()`：原生 SSE 行解析（OpenAI data-only vs Anthropic event+data）
- [ ] `XxxAdapter.chat_stream()`：原生事件→`chunk/done/error` 统一事件；首 chunk 打 TTFT
- [ ] `api/chat.py`：`StreamingResponse(media_type="text/event-stream")`；流结束后写 CallRecord
- [ ] Chat Completions 开 `stream_options.include_usage`；Messages 合并 `message_start`+`message_delta` 两段 usage
- [ ] 单测：MockTransport 喂原生 SSE 字节流，断言统一事件序列与 TTFT 打点

**验收**：`curl -N` 三模型均见多块 `data:` 分批到达，末块 `done` 含 usage/timing；chunk 拼接 ≈ 非流式 content（PRD AC2.1-2.3）。

## S6 结构化输出

**As a** 开发者，**I want** `response_format=json_object` 时三模型都保证返回合法 JSON，**so that** 可直接程序化消费。

- [ ] 三适配器实现 §5.4 策略（直传 / `text.format` / system 注入）
- [ ] orchestrator 出口 `json.loads` 强校验；失败 → `ERR_INVALID_JSON`（details 带原始文本前 500 字符）
- [ ] 单测：三协议 Mock 响应各验证合法通过 + 非法 JSON 触发统一错误

**验收**：三模型结构化调用返回可解析 JSON；PRD AC3.1/3.2 通过。

## S7 提示词模板与版本管理

**As a** 开发者，**I want** 模板的创建/列表/版本查询与调用侧 `prompt_ref` 引用，**so that** 提示词可迭代、可回滚、可复用。

- [ ] `core/templates.py`：`templates/{name}.json`（含 `versions[]`）、`{{var}}` 替换、变量集合双向校验、写入锁、`latest` 解析
- [ ] `api/templates.py`：GET 列表 / GET 单版本 / POST 新版本（同名同版本 → 409 `ERR_TEMPLATE_CONFLICT`）
- [ ] orchestrator：`prompt_ref` → 渲染成 messages（与手写 messages 互斥，违反 → 422）
- [ ] 种子模板：`code_reviewer`（两版本，v1.0.0 与 v1.1.0 内容可区分）随仓库提交
- [ ] 单测：CRUD、版本冲突、缺变量/多变量、latest 指向

**验收**：PRD AC4.1-4.3 全通过（含固定版本 vs latest 两次调用可区分）。

## S8 可观测性

**As a** 开发者，**I want** 每次调用的 token 四分类、总延迟、TTFT、重试、限流记录可查，**so that** 成本与性能可量化。

- [ ] `observability/recorder.py`：`deque(maxlen=1000)` 存 CallRecord（含失败/限流记录）
- [ ] `observability/metrics.py`：按模型聚合（调用数、成功率、token 四分类合计、TTFT/总延迟 avg+P95、retries 合计、限流拒绝数）
- [ ] `api/observability.py`：`GET /api/v1/metrics`、`GET /api/v1/calls?limit=`
- [ ] 所有调用路径（非流式/流式/错误/限流）都落记录；JSON 日志逐行含 request_id
- [ ] 单测：混合一批调用后聚合口径正确

**验收**：PRD AC5.1-5.3 通过；`/api/v1/metrics` 输出即作业"可观测数据"证据。

## S9 韧性：限流 + 重试 + 错误映射全量

**As a** 开发者，**I want** 按模型独立限流（超限 429）与指数退避重试（最多 3 次），**so that** 服务在异常下游与突发流量下可控。

- [ ] `core/ratelimit.py`：滑动窗口 per model；超限 → HTTP 429 `ERR_RATE_LIMITED`，落 rate_limited 记录，不触上游
- [ ] `core/retry.py`：`RetryPolicy(max_retries=3, base_delay_ms=1000, jitter)`；可重试集合按 §5.5；流式仅首 chunk 前重试
- [ ] orchestrator 接入两者；`retries` 字段贯穿响应/记录/日志
- [ ] `XxxClient` 上游错误 → `UpstreamError` → 统一错误码全量映射（§5.5 表）
- [ ] 单测：先 500 后 200 断言共 2 次请求且 retries=1、退避间隔近似 1s；连续 429 限流第 4 次拒绝；上游 401 不重试
- [ ] `config.verify.yaml`（限流 3/分钟）

**验收**：PRD AC6.1-6.3 通过；`CONFIG=verify` 启动后连发 4 次第 4 次 429 且其他模型不受影响。

## S10 README、验证脚本与证据收集

**As a** 验收人，**I want** README（5 分钟跑起来）+ 一键验证脚本，**so that** 六大功能均有可复核证据。

- [ ] README：架构一图流、环境变量 key 配置说明、安装/启动（含 `CONFIG=verify`）、六大功能 curl 示例、测试运行方式
- [ ] `scripts/verify.py`：按 PRD §7 追溯矩阵逐项执行并打印 `PASS/FAIL/SKIP + 证据摘要`（三模型调用、流式多块、结构化 JSON 校验、模板两版本调用、metrics 摘要、限流 429、重试证据引用单测结果）
- [ ] QA 清单：`docs/acceptance.md` 逐项贴证据输出
- [ ] 全量 `pytest` 通过

**验收**：`python scripts/verify.py` 全 PASS（无 key 项 SKIP 并明示）；作业六大验收项证据齐备。

---

## 依赖关系

```
S1 ──► S2 ──► S3 ──► S4      （S2/S3/S4 同构可并行，顺序执行即可）
              │
              ├──► S5（依赖全部适配器）
              ├──► S6（依赖适配器，S5 无关）
              ├──► S7（仅依赖 S1 骨架，但验收需任一模型可调）
              ├──► S8（依赖 S2-S4 落记录点）
              └──► S9（依赖 S2-S4 + S8 的记录结构）
S10 依赖 S1-S9 全部
```

---

*SM 阶段完成。下一步 Dev 阶段按 S1 → S10 实现。*
