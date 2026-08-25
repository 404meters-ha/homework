# Week 1：LLM 统一模型调用服务

一个 FastAPI 服务，对外暴露**一套统一 HTTP 接口**，内部用 **Java 风格适配器模式（对象适配器）** 封装三种 LLM API 协议，按请求 `model` 字段动态路由：

| 模型（对外 ID） | 底层协议 | 说明 |
|---|---|---|
| `deepseek-v4-pro` | OpenAI **Responses** API（`/v1/responses`） | 作业要求 |
| `deepseek-v4-flash` | OpenAI **Chat Completions** API（`/v1/chat/completions`） | 作业要求 |
| `deepseek-v4-flash-vision-exp` | **Anthropic Messages** API（`/v1/messages`） | 附加：多模态模型，Messages 协议演示位 |

六大能力：**统一抽象路由 / 流式输出（SSE）/ 结构化输出 / 提示词模板版本管理 / 可观测性（token 四分类 + TTFT）/ 韧性（统一错误码 + 指数退避重试 + 按模型限流）**。

> 设计文档：[docs/prd.md](docs/prd.md)（需求）· [docs/architecture.md](docs/architecture.md)（架构与协议转换矩阵）· [docs/stories.md](docs/stories.md)（故事拆分）· [docs/acceptance.md](docs/acceptance.md)（验收证据）

## 架构一图流

```
POST /api/v1/chat ──► Orchestrator（模板解析 → 限流 → 重试 → 结构化校验 → 记录）
                              │ 只依赖抽象
                     AdapterRegistry（model → 协议 → Adapter）
              ┌───────────────┼───────────────────┐
      ResponsesAdapter  MessagesAdapter  ChatCompletionsAdapter   ← Adapter（翻译层）
              │               │                  │
      ResponsesClient   MessagesClient  ChatCompletionsClient     ← Adaptee（协议方言）
              └─────── httpx ─┴──────────────────┘ → 三种上游 API
```

`ModelAdapter(ABC)` 是 Target（Java interface 对应物）；每个 `XxxClient` 是 Adaptee，只说原生协议；`XxxAdapter` 组合 Adaptee（构造器注入），只做统一 ⇄ 原生双向翻译。具体类只在 `app/main.py` 装配时出现一次。

## 快速开始

### 1. 安装依赖

```bash
cd week1
pip install -r requirements.txt        # 或用项目根的 .venv
```

### 2. 配置 API key（环境变量）

密钥经环境变量注入，变量名由 `app/config.yaml` 中 `models.*.api_key_env` 指定。启动前设置
`DEEPSEEK_PRO_API_KEY` / `DEEPSEEK_FLASH_API_KEY` / `DEEPSEEK_VISION_API_KEY` 三个变量即可；
缺失时启动日志告警，调用时返回 `ERR_UPSTREAM_AUTH`。

```bash
# bash / Git Bash
export DEEPSEEK_PRO_API_KEY=sk-...   # 其余两个同理
```

```powershell
# PowerShell
$env:DEEPSEEK_PRO_API_KEY = "sk-..."   # 其余两个同理
```

端点与模型绑定关系在 `app/config.yaml`（`base_url` / `api_key_env` / 限流参数），已预填 DeepSeek 官方端点，换服务商时改这里即可。需要代理时设置 `HTTPS_PROXY` 等标准环境变量。

### 3. 启动

```bash
# bash / Git Bash
cd week1
uvicorn app.main:app --reload          # 日常模式（限流 20 次/分钟/模型）
CONFIG=verify uvicorn app.main:app     # 验收模式（限流 3 次/分钟，用于触发 429）
```

```powershell
# PowerShell（5.1 不支持 && 与 VAR= 内联赋值）
cd week1
uvicorn app.main:app --reload          # 日常模式（限流 20 次/分钟/模型）
$env:CONFIG = "verify"                 # 验收模式（限流 3 次/分钟，用于触发 429）
uvicorn app.main:app
```

### 4. 跑验证

```bash
python scripts/verify.py               # 端到端六大功能逐项 PASS/FAIL/SKIP + 证据
python -m pytest -q                    # 43 个单元测试（协议转换矩阵/重试/限流/模板/指标）
```

### 5. 浏览器 SSE 验证台（推荐先用这个）

服务内置一个零依赖单页 UI，启动后打开 **http://127.0.0.1:8000/ui/** ：

- 下拉选模型（自动显示对应协议），输入提示词，点「▶ 流式发送」
- 输出区**打字机式逐块追加**；下方统计：首 Token 延迟（TTFT）、chunk 数、总耗时、token 四分类、retries
- 展开「事件时间轴」可见每个 SSE 事件的到达毫秒数——直接作为"逐块返回、非一次性"的验收证据
- 也支持非流式对比、结构化输出模式、中途停止（abort）

## curl 示例（六大功能）

> 注意：Windows 终端下 curl `-d` 里直接写中文可能被编码损坏，中文内容建议用 `--data @file.json`。

**① 模型列表 / 统一非流式调用（两种协议同一形状）**

```bash
curl -s http://127.0.0.1:8000/api/v1/models

curl -s -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-pro","messages":[{"role":"user","content":"hello"}]}'

curl -s -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"hello"}]}'
```

统一响应：`{"id","model","protocol","content","usage":{input/output/cache_read/cache_write},"timing":{total_ms,first_token_ms,retries}}`

**② 流式输出（SSE 逐块）**

```bash
curl -N -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-pro","stream":true,"messages":[{"role":"user","content":"count 1 to 5"}]}'
```

事件序列：`data: {"type":"chunk","delta":"..."}` × N → `data: {"type":"done","usage":{...},"timing":{含 first_token_ms}}`

**③ 结构化输出（保证合法 JSON）**

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash","response_format":{"type":"json_object"},"messages":[{"role":"user","content":"give me {\"product\":\"mouse\",\"price\":29} as json"}]}'
```

三种协议三种实现：Chat Completions 原生直传 / Responses 走 `text.format` / Anthropic 注入 system 指令 + 出口 `json.loads` 强校验（失败返回 `ERR_INVALID_JSON`）。

**④ 提示词模板：创建版本、版本引用**

```bash
# 创建 v1.0.0（占位符与 variables 声明必须一致）
curl -s -X POST http://127.0.0.1:8000/api/v1/templates -H "Content-Type: application/json" \
  -d '{"name":"translator","version":"1.0.0","template":"Translate to English: {{text}}","variables":["text"]}'

# 再创建 v1.1.0；同名同版本会 409
curl -s -X POST http://127.0.0.1:8000/api/v1/templates -H "Content-Type: application/json" \
  -d '{"name":"translator","version":"1.1.0","template":"You are a professional translator. Translate: {{text}}","variables":["text"]}'

# 固定版本 vs latest
curl -s http://127.0.0.1:8000/api/v1/templates/translator/versions/1.0.0
curl -s http://127.0.0.1:8000/api/v1/templates/translator/versions/latest

# 调用时引用模板（与 messages 互斥）
curl -s -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash-vision-exp","prompt_ref":{"name":"translator","version":"latest","variables":{"text":"good morning"}}}'
```

仓库自带种子模板 `code_reviewer`（v1.0.0 / v1.1.0，内容可区分）。

**⑤ 可观测：token 分类 + TTFT**

```bash
curl -s http://127.0.0.1:8000/api/v1/metrics   # 总量+按模型：调用数/成功率/token 四分类/avg+P95 延迟与 TTFT/重试/限流
curl -s "http://127.0.0.1:8000/api/v1/calls?limit=5"   # 调用明细（含失败与被限流记录）
```

**⑥ 韧性：限流 429 / 错误码 / 重试**

```bash
# 用 CONFIG=verify 启动后（限流 3/分钟），连发 4 次：第 4 次 429
for i in 1 2 3 4; do curl -s -o /dev/null -w "req#$i -> %{http_code}\n" -X POST \
  http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"hi"}]}'; done

# 未知模型 / 参数错误 → 统一错误体
curl -s -X POST http://127.0.0.1:8000/api/v1/chat -H "Content-Type: application/json" \
  -d '{"model":"gpt-x","messages":[{"role":"user","content":"hi"}]}'
# {"error":{"code":"ERR_MODEL_NOT_FOUND","message":"...","request_id":"req-...","details":{}}}
```

重试（网络错误/上游 429/5xx/超时 → 1s→2s→4s 退避，最多 3 次）的证据见单元测试：
`python -m pytest tests/test_orchestrator.py -v -k retry`

## 目录结构

```
week1/
├── app/
│   ├── main.py                # 组合根：装配 registry/limiter/orchestrator
│   ├── config.py|.yaml        # 模型路由表与运行参数（密钥走环境变量）
│   ├── schemas.py             # 统一模型（唯一对外契约）
│   ├── errors.py              # 14 个错误码 + 统一错误体 + 全局处理器
│   ├── adapters/              # Target(ABC) + 3×(Adaptee+Adapter) + Registry
│   ├── core/                  # orchestrator / templates / ratelimit / retry
│   ├── observability/         # recorder / metrics
│   └── api/                   # chat / models / templates / observability
├── templates/                 # 提示词模板 JSON（含种子 code_reviewer）
├── static/index.html          # SSE 验证台（/ui/，零依赖单页）
├── tests/                     # 43 个单测（httpx.MockTransport，离线可跑）
├── scripts/verify.py          # 端到端验证脚本
└── docs/                      # prd / architecture / stories / acceptance
```

## 配置速查

| 配置 | 位置 | 默认 |
|---|---|---|
| 模型→协议/端点绑定 | `app/config.yaml` | 3 模型 3 协议 |
| API key | 环境变量（`api_key_env` 指定变量名） | — |
| 重试 | `retry:` | 最多 3 次，基数 1000ms，抖动 0.3 |
| 限流 | 每模型 `rate_limit:` | 20 次/60s（verify 配置 3 次/60s） |
| 超时 | `http.timeout_seconds` | 120s |
