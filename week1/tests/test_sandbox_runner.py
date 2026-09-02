"""sandbox_runner.run_code 的沙箱行为测试。"""

import pytest

from agent.sandbox_runner import SandboxError, run_code


def test_print_and_stdout_capture():
    outcome = run_code("print('hello sandbox')")
    assert outcome.stdout == "hello sandbox\n"
    assert outcome.value_repr is None or outcome.value_repr == "None"


def test_last_expression_value_captured():
    outcome = run_code("x = 21\nx * 2")
    assert outcome.value_repr == "42"


def test_safe_import_allowed():
    outcome = run_code("import math\nmath.gcd(12, 18)")
    assert outcome.value_repr == "6"


def test_whitelist_module_transitive_deps_allowed():
    # json 内部依赖 re/enum/time 等非白名单模块，应随宿主预加载放行
    outcome = run_code("import json\nlen(json.dumps([1, 2]))")
    assert outcome.value_repr == "6"
    outcome = run_code("import datetime\ndatetime.date(2026, 9, 2).strftime('%A')")
    assert outcome.value_repr == "'Wednesday'"


def test_forbidden_import_blocked():
    with pytest.raises(SandboxError) as exc_info:
        run_code("import os")
    assert exc_info.value.code == "SANDBOX_FORBIDDEN_IMPORT"


def test_from_import_blocked():
    with pytest.raises(SandboxError) as exc_info:
        run_code("from subprocess import run")
    assert exc_info.value.code == "SANDBOX_FORBIDDEN_IMPORT"


def test_dunder_escape_blocked():
    with pytest.raises(SandboxError) as exc_info:
        run_code("().__class__.__mro__")
    assert exc_info.value.code == "SANDBOX_FORBIDDEN_ATTR"


def test_dangerous_builtin_unavailable():
    with pytest.raises(SandboxError) as exc_info:
        run_code("eval('1+1')")
    assert exc_info.value.code == "SANDBOX_RUNTIME_ERROR"


def test_syntax_error():
    with pytest.raises(SandboxError) as exc_info:
        run_code("def oops(:")
    assert exc_info.value.code == "SANDBOX_SYNTAX_ERROR"


def test_runtime_error():
    with pytest.raises(SandboxError) as exc_info:
        run_code("1 / 0")
    assert exc_info.value.code == "SANDBOX_RUNTIME_ERROR"
    assert "ZeroDivisionError" in str(exc_info.value)


def test_timeout():
    with pytest.raises(SandboxError) as exc_info:
        run_code("while True:\n    pass", timeout_seconds=0.4)
    assert exc_info.value.code == "SANDBOX_TIMEOUT"
