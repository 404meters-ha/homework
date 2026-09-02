"""最小 Python 沙箱（教学演示用，不是安全边界）。

防御手段：
- 内置函数白名单：eval/exec/open/getattr 等危险内建根本不可见；
- AST 审计（主闸）：用户代码只允许 import 白名单模块、禁止 dunder 属性访问
  （堵 ``__class__.__subclasses__`` 一类逃逸）；
- 自定义 ``__import__``（后备闸）：拒绝危险模块根名；白名单模块的传递依赖
  （如 datetime→time、json→enum）已由宿主预加载，从 sys.modules 放行；
- 守护线程 + join(timeout)：Windows 下 ``signal.alarm`` 不可用，用线程超时兜底。

已知局限：守护线程无法被强杀（超时后仍在后台自旋直到进程退出）、
不能限制内存/CPU。生产环境请使用容器/进程级隔离。
"""

from __future__ import annotations

import ast
import builtins
import importlib
import io
import sys
import threading
import time
from contextlib import redirect_stdout
from dataclasses import dataclass
from typing import Any

from .schema import ToolError

DEFAULT_TIMEOUT_SECONDS = 5.0

# 允许用户代码 import 的模块白名单（全部为纯计算类标准库）
SAFE_MODULES = frozenset(
    {
        "math", "random", "datetime", "json", "re", "itertools",
        "functools", "collections", "statistics", "string", "decimal",
        "fractions", "heapq", "bisect", "textwrap",
    }
)

# 运行时无条件拒绝的模块根名（后备闸，防 sys.modules 放行被滥用）
_DENIED_ROOTS = frozenset(
    {
        "os", "sys", "subprocess", "socket", "shutil", "ctypes", "signal",
        "threading", "multiprocessing", "concurrent", "runpy", "webbrowser",
        "importlib", "builtins", "platform", "gc", "atexit", "asyncio",
        "pickle", "pathlib", "io", "tempfile", "glob", "shlex", "site",
    }
)


def _preload_safe_modules() -> None:
    """宿主侧预加载白名单模块，使其传递依赖也进入 sys.modules。"""
    for name in sorted(SAFE_MODULES):
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 - 个别模块缺失不影响其余
            pass


_preload_safe_modules()

# 暴露给沙箱代码的内建函数白名单
SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes",
    "callable", "chr", "complex", "dict", "divmod", "enumerate", "filter",
    "float", "format", "frozenset", "hash", "hex", "int", "isinstance",
    "issubclass", "iter", "len", "list", "map", "max", "min", "next", "oct",
    "ord", "pow", "print", "range", "repr", "reversed", "round", "set",
    "slice", "sorted", "str", "sum", "tuple", "zip",
)

# 供 try/except 使用的异常类型
SAFE_EXCEPTION_NAMES = (
    "ArithmeticError", "AssertionError", "AttributeError", "Exception",
    "IndexError", "KeyError", "RuntimeError", "StopIteration", "TypeError",
    "ValueError", "ZeroDivisionError",
)


class SandboxError(ToolError):
    """沙箱内发生的错误（语法/运行时/超时/违规）。"""

    def __init__(self, message: str, code: str = "SANDBOX_ERROR"):
        super().__init__(message, code)


@dataclass
class SandboxOutcome:
    """一次沙箱执行的产出。"""

    stdout: str
    value_repr: str | None  # 最后一个表达式语句的值（repr）
    duration_ms: float


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split(".")[0]
    if level or root in _DENIED_ROOTS:
        raise SandboxError(f"禁止导入模块: {name}", "SANDBOX_FORBIDDEN_IMPORT")
    if root in SAFE_MODULES:
        return importlib.import_module(name)
    # 白名单模块的传递依赖（如 datetime→time、json→enum）：宿主已预加载，放行
    module = sys.modules.get(root)
    if module is not None:
        return module
    raise SandboxError(f"禁止导入模块: {name}", "SANDBOX_FORBIDDEN_IMPORT")


def _build_exec_globals() -> dict[str, Any]:
    safe_builtins = {name: getattr(builtins, name) for name in SAFE_BUILTIN_NAMES}
    safe_builtins.update(
        {name: getattr(builtins, name) for name in SAFE_EXCEPTION_NAMES}
    )
    safe_builtins["__import__"] = _safe_import
    return {"__name__": "sandbox", "__builtins__": safe_builtins}


def _audit(tree: ast.Module) -> None:
    """静态审计：拒绝非白名单 import 与 dunder 属性逃逸。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in SAFE_MODULES:
                    raise SandboxError(
                        f"禁止导入模块: {alias.name}", "SANDBOX_FORBIDDEN_IMPORT"
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level or root not in SAFE_MODULES:
                raise SandboxError(
                    f"禁止导入模块: {node.module}", "SANDBOX_FORBIDDEN_IMPORT"
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                raise SandboxError(
                    f"禁止访问属性 .{node.attr}", "SANDBOX_FORBIDDEN_ATTR"
                )


def run_code(code: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> SandboxOutcome:
    """在最小沙箱中执行一段 Python 代码。

    约定：代码中最后一个表达式语句的值会作为执行结果返回（类似 REPL）。
    """
    if timeout_seconds is None or timeout_seconds <= 0:
        timeout_seconds = DEFAULT_TIMEOUT_SECONDS

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError(
            f"语法错误: {exc.msg} (第 {exc.lineno} 行)", "SANDBOX_SYNTAX_ERROR"
        ) from exc
    _audit(tree)

    # 拆出最后一个表达式，主体部分先 exec，表达式再 eval 以捕获其值
    tail_expr = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        tail_expr = tree.body[-1].value
        tree.body = tree.body[:-1]
    module_code = compile(tree, "<sandbox>", "exec")
    expr_code = (
        compile(ast.Expression(tail_expr), "<sandbox>", "eval")
        if tail_expr is not None
        else None
    )

    holder: dict[str, Any] = {}

    def _job() -> None:
        try:
            exec_globals = _build_exec_globals()
            buf = io.StringIO()
            with redirect_stdout(buf):
                exec(module_code, exec_globals)  # noqa: S102 - 演示用沙箱
                value = eval(expr_code, exec_globals) if expr_code else None  # noqa: S307
            holder["stdout"] = buf.getvalue()
            holder["value"] = value
        except BaseException as exc:  # 含 SandboxError，需原样上抛
            holder["error"] = exc

    started = time.perf_counter()
    thread = threading.Thread(target=_job, name="sandbox-runner", daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    duration_ms = (time.perf_counter() - started) * 1000

    if thread.is_alive():
        raise SandboxError(
            f"执行超时（超过 {timeout_seconds:.1f}s 未结束）", "SANDBOX_TIMEOUT"
        )
    if "error" in holder:
        exc = holder["error"]
        if isinstance(exc, SandboxError):
            raise exc
        raise SandboxError(
            f"{type(exc).__name__}: {exc}", "SANDBOX_RUNTIME_ERROR"
        ) from exc

    value = holder.get("value")
    return SandboxOutcome(
        stdout=holder.get("stdout", ""),
        value_repr=repr(value),
        duration_ms=duration_ms,
    )
