"""模板存储：CRUD / 版本冲突 / latest / 变量双向校验（PRD AC4.1-4.3）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core.templates import TemplateStore
from app.errors import ErrorCode, ServiceError
from app.schemas import Message, PromptRef


@pytest.fixture()
def store(tmp_path: Path) -> TemplateStore:
    return TemplateStore(tmp_path / "templates")


def test_create_and_get_version(store: TemplateStore):
    record = store.create_version("greeter", "1.0.0", "用{{lang}}说你好", ["lang"])
    assert record["version"] == "1.0.0"
    got = store.get_version("greeter", "1.0.0")
    assert got["template"] == "用{{lang}}说你好"
    assert got["variables"] == ["lang"]


def test_latest_resolves_to_max_semver(store: TemplateStore):
    store.create_version("t", "1.0.0", "v1 {{x}}", ["x"])
    store.create_version("t", "1.1.0", "v1.1 {{x}}", ["x"])
    store.create_version("t", "0.9.0", "old {{x}}", ["x"])  # 后插入但版本更低
    assert store.get_version("t", "latest")["template"] == "v1.1 {{x}}"
    listed = store.list_templates()
    assert listed[0]["latest"] == "1.1.0"
    assert listed[0]["version_count"] == 3


def test_duplicate_version_conflicts(store: TemplateStore):
    store.create_version("t", "1.0.0", "a {{x}}", ["x"])
    with pytest.raises(ServiceError) as ei:
        store.create_version("t", "1.0.0", "b {{x}}", ["x"])
    assert ei.value.code == ErrorCode.ERR_TEMPLATE_CONFLICT
    assert ei.value.http_status == 409


def test_placeholder_declaration_mismatch_rejected(store: TemplateStore):
    with pytest.raises(ServiceError) as ei:  # 占位符有 lang，声明却只有 code
        store.create_version("t", "1.0.0", "{{lang}} + {{code}}", ["code"])
    assert ei.value.code == ErrorCode.ERR_TEMPLATE_VARIABLES


def test_bad_version_format_rejected(store: TemplateStore):
    with pytest.raises(ServiceError) as ei:
        store.create_version("t", "v1", "no vars", [])
    assert ei.value.code == ErrorCode.ERR_INVALID_REQUEST


def test_render_replaces_variables(store: TemplateStore):
    store.create_version("review", "1.0.0", "审查 {{lang}} 代码：\n{{code}}", ["lang", "code"])
    messages = store.render(PromptRef(name="review", version="1.0.0", variables={"lang": "Python", "code": "print(1)"}))
    assert messages == [Message(role="user", content="审查 Python 代码：\nprint(1)")]


def test_render_missing_variable_rejected(store: TemplateStore):
    store.create_version("review", "1.0.0", "{{lang}}", ["lang"])
    with pytest.raises(ServiceError) as ei:
        store.render(PromptRef(name="review", version="1.0.0", variables={}))
    assert ei.value.code == ErrorCode.ERR_TEMPLATE_VARIABLES
    assert ei.value.details["missing"] == ["lang"]


def test_render_unexpected_variable_rejected(store: TemplateStore):
    store.create_version("review", "1.0.0", "{{lang}}", ["lang"])
    with pytest.raises(ServiceError) as ei:
        store.render(PromptRef(name="review", version="1.0.0", variables={"lang": "Py", "extra": "x"}))
    assert ei.value.details["unexpected"] == ["extra"]


def test_template_not_found(store: TemplateStore):
    with pytest.raises(ServiceError) as ei:
        store.get_version("ghost", "latest")
    assert ei.value.code == ErrorCode.ERR_TEMPLATE_NOT_FOUND
