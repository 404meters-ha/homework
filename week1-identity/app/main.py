"""FastAPI 入口（组合根）：配置 → 适配器注册表 → 横切组件 → 路由装配。

启动：cd week1 && uvicorn app.main:app --reload
验收模式（限流阈值 3/分钟，便于触发 429）：CONFIG=verify uvicorn app.main:app
"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

# 直接运行 `python app/main.py`（或 IDE 以脚本方式调试）时没有包上下文，
# 相对导入会报 ImportError；此时把项目根加入 sys.path 并声明包名。
# 正常入口（uvicorn app.main:app / python -m app.main）不受影响。
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "app"

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse

from .adapters import build_registry
from .config import load_config
from .core.orchestrator import Orchestrator
from .core.ratelimit import SlidingWindowLimiter
from .core.templates import TemplateStore
from .errors import install_error_handlers
from .observability.recorder import CallRecorder
from .api import chat as chat_api
from .api import models as models_api
from .api import observability as observability_api
from .api import templates as templates_api

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR.parent / "templates"


class JsonFormatter(logging.Formatter):
    """结构化日志：每行一个 JSON 对象（PRD FR-5）。"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("request_id", "model", "status", "retries", "duration_ms"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("week1")
    root.handlers = [handler]
    root.setLevel(logging.INFO)


_setup_logging()
logger = logging.getLogger("week1.service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config = load_config()
    missing = config.missing_api_keys()
    if missing:
        logger.warning(
            f"以下模型缺少 API key（调用时将报 ERR_UPSTREAM_AUTH，经环境变量注入，变量名见 config.yaml）：{missing}"
        )
    registry = build_registry(config)
    limiter = SlidingWindowLimiter()
    for model_id, model_cfg in config.models.items():
        limiter.register(model_id, model_cfg.rate_limit)
    templates = TemplateStore(TEMPLATES_DIR)
    recorder = CallRecorder()
    app.state.config = config
    app.state.registry = registry
    app.state.templates = templates
    app.state.recorder = recorder
    app.state.orchestrator = Orchestrator(registry, templates, limiter, recorder, config)
    yield
    await registry.aclose()


app = FastAPI(title="LLM 统一模型调用服务（week1）", version="1.0.0", lifespan=lifespan)

install_error_handlers(app)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request.state.request_id = f"req-{uuid.uuid4().hex[:12]}"
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.get("/healthz", tags=["meta"])
async def healthz():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
async def index():
    """根路径直达 SSE 验证台（避免打开 / 看到 Not Found）。"""
    return RedirectResponse("/ui/")


@app.get("/ui/", include_in_schema=False)
async def ui_index():
    """SSE 验证台（零依赖单页）。

    no-store：页面迭代快，强制浏览器每次拉最新版，避免改完页面仍是旧内容。
    """
    return FileResponse(BASE_DIR.parent / "static" / "index.html", headers={"Cache-Control": "no-store"})


app.include_router(chat_api.router, prefix="/api/v1")
app.include_router(models_api.router, prefix="/api/v1")
app.include_router(templates_api.router, prefix="/api/v1")
app.include_router(observability_api.router, prefix="/api/v1")


if __name__ == "__main__":
    import uvicorn

    config = load_config()
    uvicorn.run("app.main:app", host=config.server.host, port=config.server.port)
