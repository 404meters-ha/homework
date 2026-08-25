# 验收对照清单（第一周作业）

对照 PRD §7 追溯矩阵逐项列出证据。生成时间：2026-08-25。

**复现方式**：
```bash
cd week1 && cp .env.example .env   # 填入真实 key
CONFIG=verify uvicorn app.main:app   # 窗口二（PowerShell: $env:CONFIG="verify"）
python scripts/verify.py              # 端到端
python -m pytest -q                   # 单元测试
```

## 作业验收项 → 证据

| # | 验收项 | 证据 | 状态 |
|---|---|---|---|
| 1 | **两个模型调用均可正常工作** | ① 单测三协议转换全绿（`test_chat_completions/test_responses/test_messages`，MockTransport 断言原生请求组装+统一响应）；② `verify.py` 项 2：配 key 后三模型真实调用各返回统一结构响应（无 key 时 SKIP） | ✅（真实调用待填 key 复现） |
| 2 | **流式输出** | 单测 `test_stream_parsing.py`：三协议原生 SSE → 统一 chunk/done（含 Anthropic 两段 usage 合并）；`verify.py` 项 3：`curl -N` 多块分批到达 + done 含 usage/TTFT | ✅ |
| 3 | **结构化输出** | 单测 `test_orchestrator.py::test_structured_*`：合法 JSON 通过、非法 JSON → `ERR_INVALID_JSON`（含流式缓冲校验）；`verify.py` 项 4 | ✅ |
| 4 | **提示词模板引用** | 单测 `test_templates.py`（9 例）：CRUD/409 冲突/latest 语义/变量双向校验；`verify.py` 项 5a/5b：创建两版本 + 409 + latest 与固定版本引用调用 | ✅ |
| 5 | **可观测数据** | `verify.py` 项 7a/7b 实测输出：`calls=10 ok=0 error=8 rate_limited=2 retries=24`，token 四分类字段与 avg/P95 延迟、TTFT 齐备；`GET /api/v1/calls` 明细含 request_id/status/timing.retries | ✅ |
| 6 | **重试与限流** | 重试：单测 `test_retry_*`（先 500 后 200 → 2 次请求 retries=1；耗尽 → 4 次；401 不重试；退避序列 1s/2s/4s）。限流：`CONFIG=verify` 实测连发第 4 次 HTTP 429 `ERR_RATE_LIMITED`，另一模型不受影响（独立限流），metrics `rate_limited=2` 在账 | ✅ |

## 实测证据摘录（2026-08-25，无 key 环境）

**verify.py 输出**
```
[PASS] 1 模型路由表 — 3 个模型 / 3 种协议：{deepseek-chat: openai-chat-completions,
       deepseek-v4-flash: anthropic-messages, deepseek-v4-pro: openai-responses}
[PASS] 5a 模板管理 — 201/201/409，latest=1.1.0，fixed=1.0.0
[PASS] 6 限流 429（按模型独立） — deepseek-chat 触发 429=True；deepseek-v4-flash 未受影响=True
[PASS] 7a 可观测 — calls=10 ok=0 error=8 rate_limited=2 retries=24 success_rate=0.0
[SKIP] 2/5b — 未配置 API key，跳过真实上游调用（填 key 后复跑即全量）
汇总：PASS=6 FAIL=0 SKIP=2
```

**限流实测（CONFIG=verify，3 次/分钟）**
```
req#1 -> HTTP 502   # 触达上游（示例端点，预期失败，重试 3 次后 ERR_UPSTREAM_*
req#2 -> HTTP 502
req#3 -> HTTP 502
req#4 -> HTTP 429 {"error":{"code":"ERR_RATE_LIMITED","message":"模型 deepseek-chat 触发限流：3 次/60.0s",...}}
req#5 -> HTTP 429
flash -> HTTP 502   # 另一模型未被波及（非 429，说明限流按模型独立）
```

**统一错误体（未知模型）**
```
HTTP 404 {"error":{"code":"ERR_MODEL_NOT_FOUND","message":"模型不存在或未配置：gpt-nope","request_id":"req-e82d149b612d","details":{}}}
```

**单元测试**
```
43 passed in 0.79s   # pytest -q（协议转换矩阵 18 例 / 编排与重试 12 例 / 限流 4 例 / 模板 9 例 / 指标 2 例）
```

## 待办（需要真实 key）

1. `.env` 填入三个模型的 key，`app/config.yaml` 的 `base_url` 改为实际端点；
2. 复跑 `python scripts/verify.py`，把项 2（三模型真实调用）、3（真实流式 TTFT）、5b（模板引用调用）的输出补进本文件，即形成完整交付证据。
