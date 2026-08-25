"""统一错误码与错误体封装（PRD FR-6，architecture §5.5）。

- ServiceError：业务层统一异常，被全局处理器翻译成统一错误体；
- UpstreamError：Adaptee（协议客户端）抛出的原生上游错误，由 from_upstream() 翻译成 ServiceError；
- RETRYABLE_CODES：仅这些错误码参与指数退避重试。
"""
from __future__ import annotations

import logging
from enum import Enum
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .schemas import ErrorBody

logger = logging.getLogger("week1.service")


class ErrorCode(str, Enum):
    ERR_MODEL_NOT_FOUND = "ERR_MODEL_NOT_FOUND"
    ERR_INVALID_REQUEST = "ERR_INVALID_REQUEST"
    ERR_TEMPLATE_NOT_FOUND = "ERR_TEMPLATE_NOT_FOUND"
    ERR_TEMPLATE_VARIABLES = "ERR_TEMPLATE_VARIABLES"
    ERR_TEMPLATE_CONFLICT = "ERR_TEMPLATE_CONFLICT"
    ERR_UPSTREAM_AUTH = "ERR_UPSTREAM_AUTH"
    ERR_UPSTREAM_REQUEST = "ERR_UPSTREAM_REQUEST"
    ERR_UPSTREAM_RATE_LIMITED = "ERR_UPSTREAM_RATE_LIMITED"
    ERR_UPSTREAM_TIMEOUT = "ERR_UPSTREAM_TIMEOUT"
    ERR_UPSTREAM_SERVER = "ERR_UPSTREAM_SERVER"
    ERR_NETWORK = "ERR_NETWORK"
    ERR_INVALID_JSON = "ERR_INVALID_JSON"
    ERR_RATE_LIMITED = "ERR_RATE_LIMITED"
    ERR_INTERNAL = "ERR_INTERNAL"


#: 可重试错误码（architecture §5.5“可重试”列）
RETRYABLE_CODES = {
    ErrorCode.ERR_UPSTREAM_TIMEOUT,
    ErrorCode.ERR_UPSTREAM_SERVER,
    ErrorCode.ERR_NETWORK,
    ErrorCode.ERR_UPSTREAM_RATE_LIMITED,
}

#: 错误码 → 本服务 HTTP 状态码；未列出的网关类错误统一 502
HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.ERR_MODEL_NOT_FOUND: 404,
    ErrorCode.ERR_TEMPLATE_NOT_FOUND: 404,
    ErrorCode.ERR_TEMPLATE_CONFLICT: 409,
    ErrorCode.ERR_RATE_LIMITED: 429,
    ErrorCode.ERR_INVALID_REQUEST: 422,
    ErrorCode.ERR_TEMPLATE_VARIABLES: 422,
    ErrorCode.ERR_UPSTREAM_TIMEOUT: 504,
    ErrorCode.ERR_INTERNAL: 500,
}
_GATEWAY_DEFAULT = 502


class ServiceError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: Optional[dict[str, Any]] = None,
        retryable: Optional[bool] = None,
    ) -> None:
        self.code = ErrorCode(code)
        self.message = message
        self.details = details or {}
        self.retryable = (self.code in RETRYABLE_CODES) if retryable is None else retryable
        super().__init__(f"{self.code.value}: {message}")

    @property
    def http_status(self) -> int:
        return HTTP_STATUS.get(self.code, _GATEWAY_DEFAULT)


class UpstreamError(Exception):
    """Adaptee 抛出的原生上游异常（HTTP 状态码 / 超时 / 网络错误）。"""

    def __init__(self, status: int, body: str = "", *, timeout: bool = False, network: bool = False) -> None:
        self.status = status
        self.body = body[:1000]
        self.timeout = timeout
        self.network = network
        super().__init__(f"upstream status={status} timeout={timeout} network={network} body={self.body!r}")


def from_upstream(exc: UpstreamError) -> ServiceError:
    """上游错误 → 统一错误码（architecture §5.5 映射表）。"""
    if exc.timeout:
        code = ErrorCode.ERR_UPSTREAM_TIMEOUT
    elif exc.network:
        code = ErrorCode.ERR_NETWORK
    elif exc.status in (401, 403):
        code = ErrorCode.ERR_UPSTREAM_AUTH
    elif exc.status == 429:
        code = ErrorCode.ERR_UPSTREAM_RATE_LIMITED
    elif exc.status in (400, 404, 422):
        code = ErrorCode.ERR_UPSTREAM_REQUEST
    else:
        code = ErrorCode.ERR_UPSTREAM_SERVER
    return ServiceError(
        code,
        f"上游返回异常（HTTP {exc.status}）",
        details={"upstream_status": exc.status, "upstream_body": exc.body},
    )


def _request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "-")


def _error_response(request: Request, exc: ServiceError) -> JSONResponse:
    body = ErrorBody(code=exc.code.value, message=exc.message, request_id=_request_id_of(request), details=exc.details)
    logger.warning(
        "request_failed",
        extra={"request_id": body.request_id, "status": exc.code.value},
    )
    return JSONResponse(status_code=exc.http_status, content={"error": body.model_dump()})


def install_error_handlers(app: FastAPI) -> None:
    """把所有异常（含 pydantic 校验失败、未捕获异常）统一翻译成错误体。"""

    @app.exception_handler(ServiceError)
    async def _service_error_handler(request: Request, exc: ServiceError) -> JSONResponse:
        return _error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": ".".join(str(x) for x in e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        wrapped = ServiceError(ErrorCode.ERR_INVALID_REQUEST, "请求参数校验失败", details={"errors": errors})
        return _error_response(request, wrapped)

    @app.exception_handler(Exception)
    async def _internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", extra={"request_id": _request_id_of(request)})
        wrapped = ServiceError(ErrorCode.ERR_INTERNAL, f"服务内部错误：{exc}")
        return _error_response(request, wrapped)
