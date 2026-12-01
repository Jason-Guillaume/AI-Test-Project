"""依赖组件、源码安全与密钥泄露检查器（Bandit / pip-audit / Gitleaks 优先 + 受控回退）。

安全约束：
- 严格校验扫描路径位于允许的工作区根目录内，禁止路径穿越与符号链接逃逸；
- 宿主机已安装 Bandit / pip-audit / Gitleaks CLI 时，使用列表参数安全子进程（shell=False）调用真实工具；
- 未安装时如实回退至基于 Python AST / 正则 / 清单解析的确定性检查，并在引擎元数据中如实标注，绝不伪造结果。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    redact_sensitive_text,
)

_BANDIT_SEVERITY_MAP = {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}

_SECRET_REGEXES: list[tuple[str, re.Pattern[str], str, str]] = [
    ("secret-private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "源码包含硬编码私钥", "critical"),
    ("secret-aws-key", re.compile(r"AKIA[0-9A-Z]{16}"), "源码包含硬编码 AWS Access Key", "critical"),
    ("secret-github-token", re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"), "源码包含硬编码 GitHub Token", "high"),
    ("secret-hardcoded-assign", re.compile(r"(?i)\b(api_key|secret_key|password|access_token)\s*=\s*['\"][^'\"\s]{8,}['\"]"), "源码疑似硬编码敏感凭据", "high"),
]


def _allowed_scan_root() -> Path:
    root = os.getenv("SECURITY_CODE_SCAN_ROOT", str(Path.cwd()))
    return Path(root).resolve()


def resolve_safe_scan_path(raw_path: str) -> Path:
    """校验待扫描路径位于受控工作区根目录内，防止任意目录读取与路径穿越。"""
    root = _allowed_scan_root()
    candidate = Path(raw_path)
    target = (candidate if candidate.is_absolute() else (root / candidate)).resolve()
    if not str(target).startswith(str(root)):
        raise AppError(403, "SCAN_PATH_OUT_OF_SCOPE", f"扫描路径 {raw_path} 超出受控工作区根目录")
    if not target.exists():
        raise AppError(404, "SCAN_PATH_NOT_FOUND", f"扫描路径不存在：{raw_path}")
    return target


def inspect_local_code_engines() -> dict[str, dict[str, Any]]:
    """探测本机 Bandit / pip-audit / Gitleaks 可执行状态。"""
    out: dict[str, dict[str, Any]] = {}
    for tool in ("bandit", "pip-audit", "gitleaks"):
        exe = shutil.which(tool)
        out[tool] = {"installed": bool(exe), "path": exe or ""}
    return out


def run_dependency_audit(
    *,
    requirements_path: str,
    guard: ScanExecutionGuard,
) -> tuple[list[ScanFindingCandidate], str]:
    """依赖组件安全检查：优先 pip-audit，未安装时执行受控依赖清单基线审计。"""
    guard.check_alive()
    req_file = resolve_safe_scan_path(requirements_path)
    if not req_file.is_file():
        raise AppError(400, "INVALID_REQUIREMENTS_FILE", "依赖清单路径必须为文件")

    pip_audit_bin = shutil.which("pip-audit")
    findings: list[ScanFindingCandidate] = []
    if pip_audit_bin:
        proc = subprocess.run(
            [pip_audit_bin, "-r", str(req_file), "-f", "json", "--progress-spinner", "off"],
            capture_output=True,
            text=True,
            timeout=min(60, guard.timeout_seconds),
            check=False,
        )
        if proc.stdout.strip().startswith("{"):
            data = json.loads(proc.stdout)
            for dep in data.get("dependencies", []):
                for vuln in dep.get("vulns", []):
                    findings.append(
                        ScanFindingCandidate(
                            rule_id=f"pip-audit-{vuln.get('id', 'vuln')}",
                            title=f"依赖漏洞 {dep.get('name')}=={dep.get('version')} ({vuln.get('id')})",
                            risk_level="high",
                            cwe_id="CWE-1104",
                            url=str(req_file.name),
                            evidence=redact_sensitive_text(vuln.get("description", ""), 300),
                            remediation=f"建议升级至修复版本：{', '.join(vuln.get('fix_versions', [])) or '最新安全版本'}",
                            engine="pip-audit",
                        )
                    )
            return findings, "pip-audit"

    # 透明回退：检查依赖清单中的不安全源与未约束版本
    lines = req_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "--extra-index-url" in line or "http://" in line:
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"dep-insecure-index-{line_no}",
                    title="依赖清单使用不安全的 HTTP 源或额外索引源",
                    risk_level="medium",
                    cwe_id="CWE-494",
                    url=f"{req_file.name}:{line_no}",
                    evidence=redact_sensitive_text(line, 200),
                    remediation="仅使用受信任的 HTTPS PyPI 镜像源并开启哈希校验",
                    engine="builtin_manifest_check",
                )
            )
        elif not any(op in line for op in ("==", ">=", "<=", "~=", "<", ">")) and not line.startswith("-"):
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"dep-unpinned-{line_no}",
                    title=f"依赖项未声明版本约束：{line}",
                    risk_level="low",
                    cwe_id="CWE-1104",
                    url=f"{req_file.name}:{line_no}",
                    evidence=f"第 {line_no} 行 '{line}' 未限定版本范围，存在供应链漂移风险",
                    remediation="为所有生产依赖显式锁定版本范围并定期执行 pip-audit 漏洞扫描",
                    engine="builtin_manifest_check",
                )
            )
    return findings, "builtin_manifest_check"


def run_source_code_audit(
    *,
    source_path: str,
    guard: ScanExecutionGuard,
) -> tuple[list[ScanFindingCandidate], str]:
    """Python 源码安全检查：优先 Bandit CLI，未安装时使用 Python AST 安全规则回退。"""
    guard.check_alive()
    target = resolve_safe_scan_path(source_path)
    bandit_bin = shutil.which("bandit")
    findings: list[ScanFindingCandidate] = []

    if bandit_bin:
        proc = subprocess.run(
            [bandit_bin, "-r", str(target), "-f", "json", "-q"],
            capture_output=True,
            text=True,
            timeout=min(60, guard.timeout_seconds),
            check=False,
        )
        if proc.stdout.strip().startswith("{"):
            data = json.loads(proc.stdout)
            for item in data.get("results", []):
                cwe_info = item.get("issue_cwe") or {}
                cwe_id = f"CWE-{cwe_info['id']}" if cwe_info.get("id") else "CWE-703"
                findings.append(
                    ScanFindingCandidate(
                        rule_id=f"bandit-{item.get('test_id', 'B000')}",
                        title=f"[{item.get('test_id')}] {item.get('issue_text', 'Bandit 安全告警')}",
                        risk_level=_BANDIT_SEVERITY_MAP.get(str(item.get("issue_severity", "MEDIUM")).upper(), "medium"),
                        cwe_id=cwe_id,
                        url=f"{Path(item.get('filename', '')).name}:{item.get('line_number', 0)}",
                        evidence=redact_sensitive_text(item.get("code", ""), 260),
                        remediation="参考 Bandit 规则修复不安全函数调用或配置",
                        engine="bandit",
                    )
                )
            return findings, "bandit"

    # 透明回退：基于 Python 标准库 ast 的确定性高危调用检查
    py_files = [target] if target.is_file() else list(target.rglob("*.py"))[:200]
    for py_file in py_files:
        guard.check_alive()
        try:
            source_text = py_file.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(source_text, filename=str(py_file))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_name = _extract_call_name(node.func)
            lineno = getattr(node, "lineno", 0)
            if func_name in {"eval", "exec"}:
                findings.append(
                    ScanFindingCandidate(
                        rule_id="ast-B307-eval-exec",
                        title=f"禁止动态代码执行调用：{func_name}()",
                        risk_level="high",
                        cwe_id="CWE-95",
                        url=f"{py_file.name}:{lineno}",
                        evidence=f"文件 {py_file.name} 第 {lineno} 行调用了高危函数 {func_name}()",
                        remediation="移除 eval/exec，改用结构化解析或白名单分发",
                        engine="builtin_python_ast",
                    )
                )
            elif func_name.startswith("subprocess.") and any(
                kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            ):
                findings.append(
                    ScanFindingCandidate(
                        rule_id="ast-B602-subprocess-shell",
                        title="subprocess 启用了 shell=True（命令注入风险）",
                        risk_level="high",
                        cwe_id="CWE-78",
                        url=f"{py_file.name}:{lineno}",
                        evidence=f"文件 {py_file.name} 第 {lineno} 行调用 {func_name}(..., shell=True)",
                        remediation="改为列表参数调用且保持 shell=False",
                        engine="builtin_python_ast",
                    )
                )
            elif func_name in {"yaml.load", "pickle.loads", "pickle.load"}:
                has_safe_loader = any(
                    kw.arg == "Loader" and _extract_call_name(kw.value).endswith("SafeLoader")
                    for kw in node.keywords
                )
                if func_name != "yaml.load" or not has_safe_loader:
                    findings.append(
                        ScanFindingCandidate(
                            rule_id="ast-B506-unsafe-deserialize",
                            title=f"不安全反序列化调用：{func_name}()",
                            risk_level="high",
                            cwe_id="CWE-502",
                            url=f"{py_file.name}:{lineno}",
                            evidence=f"文件 {py_file.name} 第 {lineno} 行调用 {func_name}()",
                            remediation="改用 yaml.safe_load 或 JSON 结构化反序列化",
                            engine="builtin_python_ast",
                        )
                    )
    return findings, "builtin_python_ast"


def run_secret_scan(
    *,
    source_path: str,
    guard: ScanExecutionGuard,
) -> tuple[list[ScanFindingCandidate], str]:
    """源码密钥泄露检查：优先 Gitleaks CLI，未安装时使用高置信度脱敏正则扫描。"""
    guard.check_alive()
    target = resolve_safe_scan_path(source_path)
    gitleaks_bin = shutil.which("gitleaks")
    findings: list[ScanFindingCandidate] = []

    if gitleaks_bin:
        proc = subprocess.run(
            [gitleaks_bin, "detect", "--no-git", "--source", str(target), "--report-format", "json", "--report-path", "-"],
            capture_output=True,
            text=True,
            timeout=min(60, guard.timeout_seconds),
            check=False,
        )
        if proc.stdout.strip().startswith("["):
            for item in json.loads(proc.stdout):
                findings.append(
                    ScanFindingCandidate(
                        rule_id=f"gitleaks-{item.get('RuleID', 'secret')}",
                        title=f"疑似密钥泄露（{item.get('RuleID', 'secret')}）",
                        risk_level="critical",
                        cwe_id="CWE-798",
                        url=f"{Path(item.get('File', '')).name}:{item.get('StartLine', 0)}",
                        evidence=f"命中规则 {item.get('RuleID')}（敏感值已脱敏）",
                        remediation="立即吊销泄露凭据并改为环境变量或加密凭据库注入",
                        engine="gitleaks",
                    )
                )
            return findings, "gitleaks"

    files = [target] if target.is_file() else [
        p for p in target.rglob("*")
        if p.is_file() and p.suffix in {".py", ".env", ".yml", ".yaml", ".json", ".txt", ".ini", ".cfg"}
    ][:200]
    for fpath in files:
        guard.check_alive()
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(text.splitlines(), start=1):
            for rule_id, pattern, title, risk in _SECRET_REGEXES:
                if pattern.search(line):
                    findings.append(
                        ScanFindingCandidate(
                            rule_id=rule_id,
                            title=title,
                            risk_level=risk,
                            cwe_id="CWE-798",
                            url=f"{fpath.name}:{line_no}",
                            evidence=redact_sensitive_text(line.strip(), 180),
                            remediation="立即移除硬编码密钥并改用加密凭据中心或环境变量",
                            engine="builtin_secret_regex",
                        )
                    )
                    break
    return findings, "builtin_secret_regex"


def _extract_call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _extract_call_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""
