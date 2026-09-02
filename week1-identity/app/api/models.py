"""GET /api/v1/models —— 可路由模型与协议。"""
from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter(tags=["models"])


@router.get("/models")
async def list_models(request: Request):
    registry = request.app.state.registry
    config = request.app.state.config
    models = []
    for model_id in registry.models():
        cfg = config.models[model_id]
        models.append(
            {
                "id": model_id,
                "protocol": cfg.protocol,
                "default_max_tokens": cfg.default_max_tokens,
                "rate_limit": cfg.rate_limit.model_dump(),
                "api_key_configured": bool(cfg.api_key),
            }
        )
    return {"models": models}
