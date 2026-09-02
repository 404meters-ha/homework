"""提示词模板：文件存储 + 版本管理 + {{var}} 变量替换（PRD FR-4）。

存储布局：templates/{name}.json —— {"name": ..., "versions": [{version, template, variables, created_at}]}
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ..errors import ErrorCode, ServiceError
from ..schemas import Message, PromptRef

_VAR_PATTERN = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _semver_key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


class TemplateStore:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, name: str) -> Path:
        return self._root / f"{name}.json"

    @staticmethod
    def _load(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    # ---------- 查询 ----------
    def list_templates(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for file in sorted(self._root.glob("*.json")):
            try:
                data = self._load(file)
            except (json.JSONDecodeError, OSError):
                continue
            versions = [v["version"] for v in data.get("versions", [])]
            out.append(
                {
                    "name": data.get("name", file.stem),
                    "versions": versions,
                    "latest": max(versions, key=_semver_key) if versions else None,
                    "version_count": len(versions),
                }
            )
        return out

    def get_version(self, name: str, version: str) -> dict[str, Any]:
        path = self._path(name)
        if not path.exists():
            raise ServiceError(ErrorCode.ERR_TEMPLATE_NOT_FOUND, f"模板不存在：{name}")
        data = self._load(path)
        versions = {v["version"]: v for v in data.get("versions", [])}
        if not versions:
            raise ServiceError(ErrorCode.ERR_TEMPLATE_NOT_FOUND, f"模板 {name} 没有任何版本")
        if version == "latest":
            version = max(versions, key=_semver_key)
        if version not in versions:
            raise ServiceError(ErrorCode.ERR_TEMPLATE_NOT_FOUND, f"模板 {name} 不存在版本 {version}")
        return versions[version]

    # ---------- 创建 ----------
    def create_version(self, name: str, version: str, template: str, variables: list[str]) -> dict[str, Any]:
        if not _SEMVER.match(version):
            raise ServiceError(ErrorCode.ERR_INVALID_REQUEST, f"版本号须为 x.y.z 形式：{version}")
        placeholders = set(_VAR_PATTERN.findall(template))
        declared = set(variables)
        if placeholders != declared:
            raise ServiceError(
                ErrorCode.ERR_TEMPLATE_VARIABLES,
                "模板变量声明与 {{}} 占位符不一致",
                details={"placeholders": sorted(placeholders), "declared": sorted(declared)},
            )
        with self._lock:
            path = self._path(name)
            data: dict[str, Any] = {"name": name, "versions": []}
            if path.exists():
                data = self._load(path)
                if any(v["version"] == version for v in data.get("versions", [])):
                    raise ServiceError(
                        ErrorCode.ERR_TEMPLATE_CONFLICT,
                        f"模板 {name} 版本 {version} 已存在",
                    )
            record = {
                "version": version,
                "template": template,
                "variables": sorted(declared),
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            data.setdefault("versions", []).append(record)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return record

    # ---------- 渲染 ----------
    def render(self, ref: PromptRef) -> list[Message]:
        """prompt_ref → 渲染后的 messages（单条 user 消息）。变量集合须与声明完全一致。"""
        record = self.get_version(ref.name, ref.version)
        declared = set(record.get("variables", []))
        provided = set(ref.variables)
        if declared != provided:
            raise ServiceError(
                ErrorCode.ERR_TEMPLATE_VARIABLES,
                f"模板 {ref.name}@{record['version']} 变量不匹配",
                details={"missing": sorted(declared - provided), "unexpected": sorted(provided - declared)},
            )
        rendered = _VAR_PATTERN.sub(lambda m: ref.variables[m.group(1)], record["template"])
        return [Message(role="user", content=rendered)]
