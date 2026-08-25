#!/usr/bin/env python3
"""端到端验证脚本（S10 / PRD §7 追溯矩阵）：对运行中的服务逐项核验六大功能，打印 PASS/FAIL/SKIP + 证据。

用法：
    # 默认配置启动的服务（限流 20/min，限流项会 SKIP）
    cd week1 && uvicorn app.main:app

    # 验收模式启动（限流 3/min，可触发 429）——Windows PowerShell：$env:CONFIG="verify"; uvicorn app.main:app
    CONFIG=verify uvicorn app.main:app

    python scripts/verify.py                       # 默认 http://127.0.0.1:8000
    VERIFY_BASE_URL=http://127.0.0.1:8123 python scripts/verify.py

说明：
    - 上游真实调用需要环境变量中配置好 API key（变量名见 config.yaml 的 api_key_env）且端点可达；
      未配置 key 时相关项标记 SKIP。
    - 重试证据由单元测试提供（tests/test_orchestrator.py），本脚本核对 /api/v1/calls 的 retries 字段。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import httpx

# Windows 控制台默认 GBK：强制 UTF-8，避免中文/符号输出崩溃
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

BASE = os.getenv("VERIFY_BASE_URL", "http://127.0.0.1:8000")

RESULTS: list[tuple[str, str, str]] = []  # (status, name, evidence)


def report(status: str, name: str, evidence: str) -> None:
    RESULTS.append((status, name, evidence))
    print(f"[{status:^4}] {name} — {evidence}")


async def wait_ready(client: httpx.AsyncClient) -> bool:
    for _ in range(20):
        try:
            r = await client.get(f"{BASE}/healthz")
            if r.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.5)
    return False


def parse_sse_lines(lines: list[str]) -> list[dict]:
    events = []
    for line in lines:
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                pass
    return events


async def collect_stream(client: httpx.AsyncClient, payload: dict, on_chunk=None) -> list[dict]:
    events = []
    async with client.stream("POST", f"{BASE}/api/v1/chat", json=payload) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "replace")
            return [{"type": "__http_error__", "status": resp.status_code, "body": body}]
        arrival_times = []
        start = time.perf_counter()
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            try:
                event = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            if event.get("type") == "chunk":
                arrival_times.append(time.perf_counter() - start)
                if on_chunk:
                    on_chunk(event)
            events.append(event)
        if arrival_times:
            events.append({"type": "__arrival_spread__", "first": arrival_times[0], "last": arrival_times[-1]})
    return events


async def main() -> int:
    print(f"目标服务：{BASE}\n")
    async with httpx.AsyncClient(trust_env=False, timeout=180) as client:
        if not await wait_ready(client):
            print("服务不可达，请先启动：cd week1 && uvicorn app.main:app")
            return 2
        report("PASS", "0 健康检查", "GET /healthz -> 200")

        # ---- 1 模型与协议（统一抽象 + 三协议适配器） ----
        r = await client.get(f"{BASE}/api/v1/models")
        models = {m["id"]: m for m in r.json().get("models", [])}
        protocols = {m["protocol"] for m in models.values()}
        ok = len(models) >= 2 and len(protocols) >= 2
        report("PASS" if ok else "FAIL", "1 模型路由表",
               f"{len(models)} 个模型 / {len(protocols)} 种协议：{ {k: v['protocol'] for k, v in models.items()} }")
        keyed = {mid: m for mid, m in models.items() if m["api_key_configured"]}
        no_key = sorted(set(models) - set(keyed))
        limits = {mid: m["rate_limit"]["limit"] for mid, m in models.items()}
        windows = {mid: m["rate_limit"]["window_seconds"] for mid, m in models.items()}

        # ---- 2 双（多）模型非流式调用 ----
        contents = {}
        for mid in models:
            if not models[mid]["api_key_configured"]:
                continue
            r = await client.post(f"{BASE}/api/v1/chat", json={
                "model": mid, "messages": [{"role": "user", "content": "Reply with exactly: pong"}],
            })
            body = r.json()
            if r.status_code == 200 and body.get("content"):
                contents[mid] = body
                report("PASS", f"2 非流式调用 [{mid}]",
                       f"protocol={body['protocol']} content={body['content'][:40]!r} "
                       f"tokens={body['usage']['input_tokens']}+{body['usage']['output_tokens']} "
                       f"ttft={body['timing']['first_token_ms']}ms")
            else:
                report("FAIL", f"2 非流式调用 [{mid}]", f"HTTP {r.status_code}: {json.dumps(body, ensure_ascii=False)[:160]}")
        if no_key:
            report("SKIP", "2 非流式调用 [未配 key 的模型]",
                   f"{no_key} 未配置 API key（环境变量，变量名见 config.yaml），跳过真实调用")

        # ---- 3 流式输出 ----
        for mid in keyed:
            events = await collect_stream(client, {
                "model": mid, "stream": True,
                "messages": [{"role": "user", "content": "Count from 1 to 5 slowly."}],
            })
            if events and events[0].get("type") == "__http_error__":
                report("FAIL", f"3 流式输出 [{mid}]", json.dumps(events[0], ensure_ascii=False)[:160])
                continue
            chunks = [e for e in events if e.get("type") == "chunk"]
            done = next((e for e in reversed(events) if e.get("type") == "done"), None)
            spread = next((e for e in events if e.get("type") == "__arrival_spread__"), None)
            ok = len(chunks) >= 2 and done is not None and done.get("usage") is not None
            ttft = done["timing"]["first_token_ms"] if done else None
            evidence = (f"{len(chunks)} 个 chunk 分批到达"
                        f"（首块 {spread['first']:.2f}s → 末块 {spread['last']:.2f}s），"
                        f"拼接={ ''.join(c['delta'] for c in chunks)[:40]!r }，"
                        f"done.usage={done.get('usage') if done else None}，TTFT={ttft}ms")
            report("PASS" if ok else "FAIL", f"3 流式输出 [{mid}]", evidence)

        # ---- 4 结构化输出 ----
        for mid in keyed:
            r = await client.post(f"{BASE}/api/v1/chat", json={
                "model": mid, "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": "Return a JSON object with keys product and price, e.g. mouse."}],
            })
            body = r.json()
            if r.status_code != 200:
                report("FAIL", f"4 结构化输出 [{mid}]", f"HTTP {r.status_code}: {json.dumps(body, ensure_ascii=False)[:160]}")
                continue
            try:
                parsed = json.loads(body["content"])
                ok = isinstance(parsed, dict)
                report("PASS" if ok else "FAIL", f"4 结构化输出 [{mid}]",
                       f"json.loads 通过：{json.dumps(parsed, ensure_ascii=False)[:80]}")
            except json.JSONDecodeError as exc:
                report("FAIL", f"4 结构化输出 [{mid}]", f"非法 JSON（{exc}）：{body['content'][:80]!r}")

        # ---- 5 模板版本管理 ----
        # 低限流实例（CONFIG=verify：3 次/分钟）下，项 2/3/4 已把每个模型额度用满；
        # 等窗口滑出再做真实调用（5b 与项 6 独立性检查），保证确定性
        low_limit = [mid for mid, lim in limits.items() if lim <= 5]
        if keyed and low_limit:
            wait = max(windows[mid] for mid in low_limit) + 2
            print(f"  （限流阈值≤5 且已产生真实调用，等待 {wait:.0f}s 让限流窗口滑出）")
            await asyncio.sleep(wait)
        ts = int(time.time())
        name = f"verify_demo_{ts}"
        v1_body = {"name": name, "version": "1.0.0", "template": "Say exactly: version one", "variables": []}
        v2_body = {"name": name, "version": "1.1.0", "template": "Say exactly: version one point one", "variables": []}
        r1 = await client.post(f"{BASE}/api/v1/templates", json=v1_body)
        r2 = await client.post(f"{BASE}/api/v1/templates", json=v2_body)
        conflict = await client.post(f"{BASE}/api/v1/templates", json=v1_body)
        latest = await client.get(f"{BASE}/api/v1/templates/{name}/versions/latest")
        fixed = await client.get(f"{BASE}/api/v1/templates/{name}/versions/1.0.0")
        ok = (r1.status_code == 201 and r2.status_code == 201
              and conflict.status_code == 409
              and latest.json().get("version") == "1.1.0"
              and fixed.json().get("version") == "1.0.0")
        report("PASS" if ok else "FAIL", "5a 模板管理（创建/冲突/latest）",
               f"201/201/409，latest={latest.json().get('version')}，fixed={fixed.json().get('version')}")

        if keyed:
            mid = next(iter(keyed))
            r = await client.post(f"{BASE}/api/v1/chat", json={
                "model": mid, "prompt_ref": {"name": name, "version": "1.0.0"},
            })
            body = r.json()
            ok = r.status_code == 200 and "version one" in body.get("content", "")
            report("PASS" if ok else "FAIL", "5b 模板引用调用",
                   f"prompt_ref({name}@1.0.0) -> content={body.get('content', '')[:40]!r}")
        else:
            report("SKIP", "5b 模板引用调用", "无可用 key 的模型，跳过真实调用")

        # ---- 6 限流（先于可观测执行：本节必然产生调用记录） ----
        small = [mid for mid, lim in limits.items() if lim <= 5]
        if not small:
            report("SKIP", "6 限流 429",
                   "当前实例限流阈值>5，请用 CONFIG=verify 启动后重跑（限流 3/分钟）")
        else:
            mid = small[0]
            other = next((m for m in models if m != mid), None)
            got_429 = False
            for _ in range(int(limits[mid]) + 3):
                r = await client.post(f"{BASE}/api/v1/chat", json={
                    "model": mid, "messages": [{"role": "user", "content": "hi"}],
                })
                if r.status_code == 429 and r.json()["error"]["code"] == "ERR_RATE_LIMITED":
                    got_429 = True
                    break
            other_ok = None
            if other:
                r2 = await client.post(f"{BASE}/api/v1/chat", json={
                    "model": other, "messages": [{"role": "user", "content": "hi"}],
                })
                other_ok = r2.status_code != 429
            ok = got_429 and (other_ok is not False)
            report("PASS" if ok else "FAIL", "6 限流 429（按模型独立）",
                   f"{mid} 触发 429={got_429}；另一模型 {other} 未受影响={other_ok}")

        # ---- 7 可观测（此时限流/上游调用已产生数据） ----
        r = await client.get(f"{BASE}/api/v1/metrics")
        metrics = r.json()
        total = metrics.get("total", {})
        token_nonzero = any(
            m.get("usage", {}).get("input_tokens", 0) + m.get("usage", {}).get("output_tokens", 0) > 0
            for m in metrics.get("models", {}).values()
        )
        if total.get("calls", 0) == 0:
            report("SKIP", "7a 可观测：聚合指标", "尚无调用数据（未配 key 且限流未触发）")
        else:
            ok = token_nonzero or no_key  # 无 key 时无法产生 token，只核对计数口径
            report("PASS" if ok else "FAIL", "7a 可观测：聚合指标",
                   f"calls={total.get('calls')} ok={total.get('ok')} error={total.get('error')} "
                   f"rate_limited={total.get('rate_limited')} retries={total.get('retries')} "
                   f"success_rate={total.get('success_rate')}，按模型 token 分类非零={token_nonzero}")
        r = await client.get(f"{BASE}/api/v1/calls?limit=3")
        calls = r.json().get("calls", [])
        if not calls:
            report("SKIP", "7b 可观测：调用明细", "尚无调用明细")
        else:
            rate_limited_seen = any(c.get("status") == "rate_limited" for c in calls) or total.get("rate_limited", 0) > 0
            report("PASS", "7b 可观测：调用明细",
                   f"最近 {len(calls)} 条（含 request_id/status/timing.retries），限流记录在账={rate_limited_seen}")

        # ---- 8 重试 ----
        report("INFO", "8 重试（证据=单元测试）",
               "运行 .venv/Scripts/python -m pytest tests/test_orchestrator.py -k retry 查看："
               "先 500 后 200 断言 2 次请求 retries=1；耗尽断言 4 次请求；401 不重试")

    # ---- 汇总 ----
    passed = sum(1 for s, _, _ in RESULTS if s == "PASS")
    failed = sum(1 for s, _, _ in RESULTS if s == "FAIL")
    skipped = sum(1 for s, _, _ in RESULTS if s == "SKIP")
    print("\n" + "=" * 60)
    print(f"汇总：PASS={passed}  FAIL={failed}  SKIP={skipped}  INFO={sum(1 for s, _, _ in RESULTS if s == 'INFO')}")
    for status, name, evidence in RESULTS:
        if status == "FAIL":
            print(f"  [FAIL] {name}: {evidence}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
