"""受控 Web 与接口安全检查器统一导出入口（向后兼容）。

实际检查实现按职责拆分在：
- passive_web_checks.py：受控 HTTP 请求、安全响应头、TLS 证书与会话 Cookie 检查；
- active_web_checks.py：访问权限、跨项目越权隔离、输入校验与敏感信息泄露检查。
"""
from __future__ import annotations

from app.modules.security_testing.active_web_checks import (
    run_access_control_and_isolation_checks,
    run_input_validation_and_leak_checks,
)
from app.modules.security_testing.passive_web_checks import (
    controlled_http_call as _controlled_call,
)
from app.modules.security_testing.passive_web_checks import (
    run_auth_session_check,
    run_headers_check,
    run_tls_check,
)

__all__ = [
    "_controlled_call",
    "run_access_control_and_isolation_checks",
    "run_auth_session_check",
    "run_headers_check",
    "run_input_validation_and_leak_checks",
    "run_tls_check",
]
