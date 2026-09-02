"""第一周作业：DeepSeek Agent Loop + Tool Runtime 演示入口。

用法：
    python main.py                                  # 运行内置示例问题
    python main.py 帮我查一下上海天气                  # 自定义问题

运行前：
    pip install -r requirements.txt
    设置环境变量 DEEPSEEK_API_KEY（DeepSeek 平台申请）
"""

from __future__ import annotations

import asyncio
import sys
import time

from agent.llm import LLMConfigError
from agent.loop import AgentLoopError, agent_loop

DEFAULT_QUESTION = "今天星期几？北京什么天气？"


async def main() -> None:
    question = " ".join(sys.argv[1:]).strip() or DEFAULT_QUESTION
    started = time.perf_counter()
    answer = await agent_loop(question, verbose=True)
    elapsed = time.perf_counter() - started

    print("\n" + "=" * 60)
    print(f"用户: {question}")
    print(f"最终答案: {answer}")
    print(f"运行时长: {elapsed:.2f}s")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except LLMConfigError as exc:
        print(f"[配置错误] {exc}")
        sys.exit(1)
    except AgentLoopError as exc:
        print(f"[Agent 异常] {exc}")
        sys.exit(2)
