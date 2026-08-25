"""提示词模板管理 API（PRD FR-4）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core.templates import TemplateStore

router = APIRouter(prefix="/templates", tags=["templates"])


class CreateTemplateVersion(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    version: str
    template: str = Field(min_length=1)
    variables: list[str] = []


@router.get("")
async def list_templates(request: Request):
    store: TemplateStore = request.app.state.templates
    return {"templates": store.list_templates()}


@router.get("/{name}/versions/{version}")
async def get_template_version(name: str, version: str, request: Request):
    store: TemplateStore = request.app.state.templates
    return store.get_version(name, version)


@router.post("", status_code=201)
async def create_template_version(payload: CreateTemplateVersion, request: Request):
    store: TemplateStore = request.app.state.templates
    record = store.create_version(payload.name, payload.version, payload.template, payload.variables)
    return {"created": True, "name": payload.name, **record}
