# 验收对照清单（第一周作业）

对照 PRD §7 追溯矩阵逐项列出证据。生成时间：2026-08-25。

**复现方式**（前置：API key 已就绪，变量名见 `app/config.yaml` 的 `api_key_env`。
窗口二跑服务，窗口三跑验证）：

```bash
# bash / Git Bash
cd week1
CONFIG=verify uvicorn app.main:app   # 窗口二
python scripts/verify.py              # 窗口三：端到端
python -m pytest -q                   # 窗口三：单元测试
```

```powershell
# PowerShell（5.1 不支持 VAR= 内联赋值，用 $env: 代替）
cd week1
$env:CONFIG = "verify"                 # 窗口二：先设环境变量
uvicorn app.main:app
python scripts/verify.py               # 窗口三：端到端
python -m pytest -q                    # 窗口三：单元测试
```

> 注：verify.py 在低限流实例（CONFIG=verify，3 次/分钟）上会先完成项 2/3/4 的真实调用，
> 随后自动等待约 62s 让限流窗口滑出，再执行项 5b/6——这是脚本为确保限流与独立性检查
> 确定可复现而设计的节奏，属正常现象。

## 作业验收项 → 证据

| # | 验收项 | 证据 | 状态 |
|---|---|---|---|
| 1 | **两个模型调用均可正常工作** | ① 单测三协议转换全绿（`test_chat_completions/test_responses/test_messages`，MockTransport 断言原生请求组装+统一响应）；② `verify.py` 项 2：三模型真实调用各返回统一结构响应（`content='pong'`，tokens/TTFT 齐备；路由表 3 种协议：Responses / Chat Completions / Messages） | ✅ |
| 2 | **流式输出** | 单测 `test_stream_parsing.py`：三协议原生 SSE → 统一 chunk/done（含 Anthropic 两段 usage 合并）；`verify.py` 项 3：三模型各 14 个 chunk 分批到达 + done 含 usage/TTFT；UI 验证台（/ui/，默认提示词）三协议实测《蜀道难》322/322/328 个 chunk 打字机式逐块输出、全文完整、TTFT 1103/16433/4939ms | ✅ |
| 3 | **结构化输出** | 单测 `test_orchestrator.py::test_structured_*`：合法 JSON 通过、非法 JSON → `ERR_INVALID_JSON`（含流式缓冲校验）；`verify.py` 项 4：三模型真实调用均返回可 `json.loads` 的对象 | ✅ |
| 4 | **提示词模板引用** | 单测 `test_templates.py`（9 例）：CRUD/409 冲突/latest 语义/变量双向校验；`verify.py` 项 5a/5b：创建两版本 + 409 + latest 与固定版本引用调用（`content='version one'`） | ✅ |
| 5 | **可观测数据** | `verify.py` 项 7a/7b 实测输出：`calls=14 ok=13 error=0 rate_limited=1 retries=0`，token 四分类字段与 avg/P95 延迟、TTFT 齐备；`GET /api/v1/calls` 明细含 request_id/status/timing.retries | ✅ |
| 6 | **重试与限流** | 重试：单测 `test_retry_*`（先 500 后 200 → 2 次请求 retries=1；耗尽 → 4 次；401 不重试；退避序列 1s/2s/4s）。限流：`CONFIG=verify` 实测连发第 4 次 HTTP 429 `ERR_RATE_LIMITED`，另一模型不受影响（独立限流），metrics `rate_limited=1` 在账 | ✅ |

## 实测证据摘录（2026-08-25，真实 key + 真实上游）

**verify.py 输出**
```
[PASS] 0 健康检查 — GET /healthz -> 200
[PASS] 1 模型路由表 — 3 个模型 / 3 种协议：{deepseek-v4-flash: openai-chat-completions,
       deepseek-v4-flash-vision-exp: anthropic-messages, deepseek-v4-pro: openai-responses}
[PASS] 2 非流式调用 [deepseek-v4-flash] — protocol=openai-chat-completions content='pong' tokens=89+16 ttft=646.3ms
[PASS] 2 非流式调用 [deepseek-v4-flash-vision-exp] — protocol=anthropic-messages content='pong' tokens=89+48 ttft=916.9ms
[PASS] 2 非流式调用 [deepseek-v4-pro] — protocol=openai-responses content='pong' tokens=89+26 ttft=1181.1ms
[PASS] 3 流式输出 [deepseek-v4-flash] — 14 个 chunk 分批到达（首块 0.68s → 末块 0.75s），
       拼接='1... 2... 3... 4... 5.'，done.usage 齐备，TTFT=677.8ms
[PASS] 3 流式输出 [deepseek-v4-flash-vision-exp] — 14 个 chunk 分批到达（首块 0.94s → 末块 1.00s），TTFT=944.4ms
[PASS] 3 流式输出 [deepseek-v4-pro] — 14 个 chunk 分批到达（首块 1.48s → 末块 1.61s），TTFT=1479.9ms
[PASS] 4 结构化输出 [deepseek-v4-flash] — json.loads 通过：{"product": "mouse", "price": 19.99}
[PASS] 4 结构化输出 [deepseek-v4-flash-vision-exp] — json.loads 通过：{"product": "mouse", "price": 19.99}
[PASS] 4 结构化输出 [deepseek-v4-pro] — json.loads 通过：{"product": "mouse", "price": null}
  （限流阈值≤5 且已产生真实调用，等待 62s 让限流窗口滑出）
[PASS] 5a 模板管理（创建/冲突/latest） — 201/201/409，latest=1.1.0，fixed=1.0.0
[PASS] 5b 模板引用调用 — prompt_ref(verify_demo_…@1.0.0) -> content='version one'
[PASS] 6 限流 429（按模型独立） — deepseek-v4-flash 触发 429=True；另一模型 deepseek-v4-flash-vision-exp 未受影响=True
[PASS] 7a 可观测 — calls=14 ok=13 error=0 rate_limited=1 retries=0 success_rate=0.9286
[PASS] 7b 可观测：调用明细 — 最近 3 条（含 request_id/status/timing.retries），限流记录在账=True
汇总：PASS=16 FAIL=0 SKIP=0
```

**限流实测（CONFIG=verify，3 次/分钟，真实上游）**
```
req#1 -> HTTP 200   # 前 3 次正常触达上游并返回
req#2 -> HTTP 200
req#3 -> HTTP 200
req#4 -> HTTP 429 {"error":{"code":"ERR_RATE_LIMITED","message":"模型 deepseek-v4-flash 触发限流：3 次/60.0s",...}}
vision-exp -> HTTP 200   # 另一模型未被波及（非 429，说明限流按模型独立）
```

**统一错误体（未知模型）**
```
HTTP 404 {"error":{"code":"ERR_MODEL_NOT_FOUND","message":"模型不存在或未配置：gpt-nope","request_id":"req-e82d149b612d","details":{}}}
```

**FR-2 UI 验证台实测（2026-08-25，`/ui/` 默认提示词：唐诗·蜀道难）**
```
system: 你是一个无情的输出唐诗的机器，只输出唐诗，不要输出其他任何东西。
user:   背诵李白的蜀道难

[deepseek-v4-flash]          322 个 chunk 打字机式逐块到达，首块 1.56s，
    TTFT=1102.7ms，usage={input:108, output:360}，全文 343 字完整收尾"…侧身西望长咨嗟"
[deepseek-v4-pro]            322 个 chunk，TTFT=16433.1ms（推理型，首 token 前思考期长），
    usage={input:108, output:1275}，全文 347 字完整
[deepseek-v4-flash-vision-exp] 328 个 chunk，TTFT=4938.5ms，usage={input:108, output:863}，全文 374 字完整

浏览器打开 http://127.0.0.1:8000/ui/ 可实时复现：输出区逐块追加（打字机效果），
展开「事件时间轴」可见每个 SSE 事件到达毫秒数——"逐块返回、非一次性"的直接证据。
（为容纳推理型模型的思考 token，default_max_tokens 已调至 2048。）

**单元测试**
```
43 passed in 0.65s   # pytest -q（协议转换矩阵 18 例 / 编排与重试 12 例 / 限流 4 例 / 模板 9 例 / 指标 2 例）
```

## 真实上游配置（2026-08-25 已落地）

1. `app/config.yaml` 与 `app/config.verify.yaml` 的 `base_url` 已改为 DeepSeek 官方端点，
   3 模型 3 协议全部挂载真实路由：
   `deepseek-v4-pro` → Responses（`https://api.deepseek.com/v1`）、
   `deepseek-v4-flash` → Chat Completions（`https://api.deepseek.com/v1`）、
   `deepseek-v4-flash-vision-exp` → Anthropic Messages（`https://api.deepseek.com/anthropic/v1`，
   多模态模型，Messages 协议演示位）。
2. 期间修复两处实现问题：
   - `app/config.py` 环境变量读取路径修正；
   - `scripts/verify.py` 在低限流实例上项 2/3/4 会把各模型额度用满，使项 5b/6 被误伤 →
     已改为在真实调用后等待限流窗口滑出再执行后续项。
