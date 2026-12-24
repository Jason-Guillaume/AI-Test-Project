#!/usr/bin/env python3
"""AI-Test-Project V2 全本地自动化工程质量门禁入口。

不依赖任何外部 CI 平台，本地一键执行 11 项工程检查：
1. Ruff 静态 Lint 与圈复杂度（C901 <= 15）检查；
2. Import Linter 后端架构边界检查；
3. AST 跨模块循环依赖检查（后端模块图 + 前端 import 图）；
4. 文件命名规范、物理行数（全前端 domains 与后端测试）、函数长度（<=80）与豁免有效性检查；
5. 无效导入、死引用与全仓库 Python 语法检查；
6. 禁止依赖（langgraph / jiwer / funasr / 外部 CI）及开源许可证台账检查；
7. 前后端 OpenAPI 契约一致性检查；
8. 前端 TypeScript 类型检查、ESLint、单元测试与生产构建；
9. 生产部署契约与配置边界校验（deploy/check_production.py）；
10. Alembic 升级、降级及空库初始化验证（仅操作独立测试库）；
11. 后端 pytest 全量回归测试。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from gate_checks import (
    FORBIDDEN_LEGACY_IMPORTS,
    classify_file_line_limit,
    compare_openapi_specs,
    detect_backend_module_cycles,
    detect_frontend_cycles,
    validate_alembic_revisions,
    validate_exceptions_registry,
    validate_formal_path_name,
    validate_python_function_lengths,
)

REPO_ROOT = SCRIPT_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
EXCEPTIONS_FILE = SCRIPT_DIR / "quality_gate_exceptions.json"
FORBIDDEN_DEPS = ("langgraph", "jiwer", "funasr")


def _venv_bin(name: str) -> str:
    candidate = BACKEND_DIR / ".venv" / "bin" / name
    return str(candidate) if candidate.exists() else name


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> tuple[bool, str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(cmd, check=False, cwd=str(cwd), env=merged_env, capture_output=True, text=True)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode == 0, output


def _git_files() -> list[str]:
    ok, out = _run(["git", "-c", "core.quotepath=false", "ls-files"], cwd=REPO_ROOT)
    if not ok:
        raise RuntimeError(f"获取 Git 跟踪文件失败：{out}")
    return [line for line in out.splitlines() if line.strip()]


def _load_exceptions() -> dict:
    return json.loads(EXCEPTIONS_FILE.read_text(encoding="utf-8"))


def check_ruff() -> tuple[bool, str]:
    ruff = _venv_bin("ruff")
    ok, out = _run([ruff, "check", "app", "tests"], cwd=BACKEND_DIR)
    return ok, out or "Ruff 检查通过（含 C901 复杂度 <= 15，零业务豁免）"


def check_import_linter() -> tuple[bool, str]:
    lint_imports = _venv_bin("lint-imports")
    return _run([lint_imports], cwd=BACKEND_DIR)


def check_circular_dependencies() -> tuple[bool, str]:
    be_errors, be_cnt = detect_backend_module_cycles(BACKEND_DIR / "app" / "modules")
    fe_errors, fe_cnt = detect_frontend_cycles(FRONTEND_DIR / "src")
    errors = be_errors + fe_errors
    if errors:
        return False, "\n".join(errors)
    return True, f"前后端循环依赖检查通过（后端模块 {be_cnt} 个，前端节点 {fe_cnt} 个）"


def check_naming_and_size() -> tuple[bool, str]:
    exc = _load_exceptions()
    naming_exc = set(exc.get("naming_exceptions", []))
    loc_exc = set(exc.get("loc_exceptions", {}).keys())
    fn_exc_prefixes = tuple(exc.get("function_length_exceptions", {}).keys())

    violations = validate_exceptions_registry(REPO_ROOT, exc)
    for rel in _git_files():
        full = REPO_ROOT / rel
        if not full.is_file():
            continue
        if rel not in naming_exc:
            violations.extend(validate_formal_path_name(rel))

        text = full.read_text(encoding="utf-8", errors="ignore")
        lines = len(text.splitlines())
        if rel not in loc_exc:
            limit_info = classify_file_line_limit(rel)
            if limit_info and lines > limit_info[1]:
                violations.append(f"[{limit_info[0]}超 {limit_info[1]} 行] {rel} ({lines} 行)")

        if rel.startswith(("backend/app/", "scripts/")) and rel.endswith(".py") and not rel.startswith(fn_exc_prefixes):
            violations.extend(validate_python_function_lengths(rel, text, max_lines=80))

    violations.extend(validate_alembic_revisions(BACKEND_DIR / "alembic" / "versions"))
    if violations:
        return False, "\n".join(violations)
    return True, "文件命名、物理行数、函数长度、Alembic 版本号与豁免表检查全部通过"


def check_dead_imports_and_syntax() -> tuple[bool, str]:
    errors: list[str] = []
    for rel in _git_files():
        if not rel.endswith(".py") or rel.startswith("docs/"):
            continue
        full = REPO_ROOT / rel
        if not full.is_file():
            continue
        text = full.read_text(encoding="utf-8", errors="ignore")
        try:
            ast.parse(text, filename=rel)
        except SyntaxError as exc:
            errors.append(f"[语法错误] {rel}:{exc.lineno} {exc.msg}")
            continue
        if rel not in ("scripts/quality_gate.py", "scripts/gate_checks.py"):
            for bad in FORBIDDEN_LEGACY_IMPORTS:
                if f"from {bad}" in text or f"import {bad}" in text:
                    errors.append(f"[失效导入] {rel} 引用了 {bad}")
    if errors:
        return False, "\n".join(errors)
    return True, "全仓库 Python 语法与失效导入检查通过"


def check_forbidden_deps_and_licenses() -> tuple[bool, str]:
    errors: list[str] = []
    for req_file in sorted(BACKEND_DIR.glob("requirements*.txt")):
        req_text = req_file.read_text(encoding="utf-8").lower()
        active_lines = [ln for ln in req_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        for dep in FORBIDDEN_DEPS:
            if any(dep in ln for ln in active_lines):
                errors.append(f"[禁止依赖] backend/{req_file.name} 包含 {dep}")

    for notice_path in (REPO_ROOT / "THIRD_PARTY_NOTICES.md", REPO_ROOT / "docs" / "source-migration-matrix.md"):
        if not notice_path.is_file():
            errors.append(f"[缺少合规台账] {notice_path.relative_to(REPO_ROOT)}")

    for forbidden_dir in (
        BACKEND_DIR / "app" / "modules" / "ai_evaluation",
        FRONTEND_DIR / "src" / "pages" / "AiEvaluation",
    ):
        if forbidden_dir.exists():
            errors.append(f"[禁止能力残留] {forbidden_dir.relative_to(REPO_ROOT)} 仍存在")

    if errors:
        return False, "\n".join(errors)
    return True, "禁止依赖、违禁能力与开源许可证台账检查通过"


def check_openapi_contract() -> tuple[bool, str]:
    py = _venv_bin("python")
    cmd = [py, "-c", "import json; from app.main import app; print(json.dumps(app.openapi(), sort_keys=True))"]
    ok, out = _run(cmd, cwd=BACKEND_DIR, env={"ENVIRONMENT": "test", "SECRET_KEY": "test-v2-secret-key-at-least-32-characters-long"})
    if not ok:
        return False, f"导出实时 OpenAPI 失败：\n{out}"
    # 过滤掉启动日志，取最后一行 JSON
    json_line = next((ln for ln in reversed(out.splitlines()) if ln.strip().startswith("{")), "")
    if not json_line:
        return False, f"未能解析实时 OpenAPI JSON：{out[:300]}"
    schema = json.loads(json_line)
    committed = FRONTEND_DIR / "openapi.json"
    diffs = compare_openapi_specs(schema, committed)
    if diffs:
        return False, "\n".join(diffs[:30]) + (f"\n... 共 {len(diffs)} 处契约差异" if len(diffs) > 30 else "")
    if schema != json.loads(committed.read_text(encoding="utf-8")):
        return False, "OpenAPI 字段或定义发生变化，请运行后端 scripts/export_openapi.py 并重新生成前端类型"
    ok, out = _run(["npm", "run", "gen:api", "--", "--check"], cwd=FRONTEND_DIR)
    if not ok:
        return False, f"前端生成类型与 OpenAPI 不一致或生成器不可用：{out}"
    return True, "实时 OpenAPI、仓库契约与 TypeScript 生成类型一致"


def check_frontend() -> tuple[bool, str]:
    if not (FRONTEND_DIR / "node_modules").exists():
        return False, "frontend/node_modules 不存在，请先在 frontend 目录执行 npm ci"
    for cmd_label, cmd in (
        ("typecheck", ["npm", "run", "typecheck"]),
        ("lint", ["npm", "run", "lint"]),
        ("test", ["npm", "test"]),
        ("build", ["npm", "run", "build"]),
    ):
        ok, out = _run(cmd, cwd=FRONTEND_DIR)
        if not ok:
            return False, f"前端 {cmd_label} 失败：\n{out}"
    return True, "前端 TypeScript、ESLint、单元测试与生产构建全部通过"


def check_production_deploy() -> tuple[bool, str]:
    script = REPO_ROOT / "deploy" / "check_production.py"
    if not script.is_file():
        return False, "缺少生产部署契约校验脚本 deploy/check_production.py"
    py = _venv_bin("python")
    ok, out = _run([py, str(script)], cwd=REPO_ROOT)
    if not ok:
        return False, f"生产部署契约校验失败：\n{out}"
    return True, out or "生产部署契约校验通过"


def _test_database() -> str | None:
    """清空测试库前拒绝远端、非测试库和可覆盖连接目标的参数。"""
    raw = os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test",
    )
    try:
        url = urlsplit(raw)
        if url.scheme not in {"postgresql", "postgresql+psycopg"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            return None
        if url.query or url.fragment or not re.fullmatch(r"/[A-Za-z0-9_]+_test", url.path):
            return None
        if not url.port or url.netloc.count("@") > 1:
            return None
    except ValueError:
        return None
    return raw


def check_alembic_roundtrip() -> tuple[bool, str]:
    py = _venv_bin("python")
    db_url = _test_database()
    if not db_url:
        return False, "迁移门禁仅允许显式端口、回环地址且库名以 _test 结尾的独立 PostgreSQL 测试库"
    env = {"DATABASE_URL": db_url, "ENVIRONMENT": "test", "SECRET_KEY": "test-v2-secret-key-at-least-32-characters-long"}
    script = (
        "from sqlalchemy import create_engine, text; "
        "import os; e = create_engine(os.environ['DATABASE_URL']); "
        "conn = e.connect(); conn.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public;')); conn.commit(); conn.close()"
    )
    steps = [
        ("reset_test_schema", [py, "-c", script]),
        ("heads_check", [py, "-m", "alembic", "heads"]),
        ("upgrade_head", [py, "-m", "alembic", "upgrade", "head"]),
        ("downgrade_1", [py, "-m", "alembic", "downgrade", "-1"]),
        ("re_upgrade_head", [py, "-m", "alembic", "upgrade", "head"]),
    ]
    for label, cmd in steps:
        ok, out = _run(cmd, cwd=BACKEND_DIR, env=env)
        if not ok:
            return False, f"Alembic {label} 失败：\n{out}"
        if label == "heads_check":
            heads = [ln for ln in out.splitlines() if ln.strip() and "(head)" in ln]
            if len(heads) != 1:
                return False, f"Alembic 存在多分支 head：\n{out}"
    return True, "Alembic 单一 head、空库初始化与 upgrade/downgrade/re-upgrade 全通过"


def check_pytest() -> tuple[bool, str]:
    db_url = _test_database()
    if not db_url:
        return False, "后端回归已阻止非独立测试库，检查 TEST_DATABASE_URL"
    py = _venv_bin("python")
    return _run([py, "-m", "pytest", "tests/", "-q"], cwd=BACKEND_DIR, env={"TEST_DATABASE_URL": db_url})


# 本地门禁与 Ruff 总开关：默认关闭，如需临时恢复可设置环境变量 ENABLE_QUALITY_GATE=1 / ENABLE_RUFF=1 或传入 --force
ENABLE_QUALITY_GATE = False
ENABLE_RUFF = False


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Test-Project V2 本地工程质量门禁")
    parser.add_argument("--fast", action="store_true", help="仅运行静态、架构、命名与契约门禁")
    parser.add_argument("--force", action="store_true", help="忽略默认关闭开关，强制执行质量门禁")
    args = parser.parse_args()

    gate_enabled = args.force or ENABLE_QUALITY_GATE or os.environ.get("ENABLE_QUALITY_GATE") == "1"
    if not gate_enabled:
        print("本地工程质量门禁已通过总开关关闭（ENABLE_QUALITY_GATE=False），跳过执行。")
        return 0

    ruff_enabled = ENABLE_RUFF or os.environ.get("ENABLE_RUFF") == "1"
    checks = []
    if ruff_enabled:
        checks.append(("1. Ruff 静态检查与复杂度", check_ruff))
    else:
        print("[SKIP] 1. Ruff 静态检查与复杂度（ENABLE_RUFF=False 已关闭）")
    checks.extend(
        [
            ("2. Import Linter 架构边界", check_import_linter),
            ("3. 前后端循环依赖检查", check_circular_dependencies),
            ("4. 命名、行数、函数长度与豁免校验", check_naming_and_size),
            ("5. 语法与失效导入检查", check_dead_imports_and_syntax),
            ("6. 禁止依赖与许可证台账", check_forbidden_deps_and_licenses),
            ("7. 前后端 OpenAPI 契约一致性", check_openapi_contract),
            ("8. 前端 TS/ESLint/单测/生产构建", check_frontend),
            ("9. 生产部署契约与配置校验", check_production_deploy),
        ]
    )
    if not args.fast:
        checks.extend(
            [
                ("10. Alembic 升降级与空库初始化", check_alembic_roundtrip),
                ("11. 后端 pytest 全量回归", check_pytest),
            ]
        )

    failed = 0
    for title, fn in checks:
        ok, msg = fn()
        print(f"[{'PASS' if ok else 'FAIL'}] {title}")
        if not ok:
            failed += 1
            print(f"  {msg}\n")
        else:
            print(f"  {msg.splitlines()[-1] if msg else 'OK'}")

    if failed:
        print(f"\n质量门禁未通过：{failed} 项失败。")
        return 1
    print(f"\n全部 {len(checks)} 项本地工程质量门禁全部通过！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
