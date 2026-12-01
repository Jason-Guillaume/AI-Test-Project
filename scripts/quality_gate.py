#!/usr/bin/env python3
"""AI-Test-Project V2 全本地自动化工程质量门禁入口。

不依赖任何外部 CI 平台，本地一键执行以下 9 项工程检查：
1. Ruff 静态 Lint 与圈复杂度（C901 <= 15）检查；
2. Import Linter 后端架构边界检查；
3. AST 跨模块循环依赖检查（后端模块图 + 前端 import 图）；
4. 文件命名规范、物理行数（Py<=400 / Page<=300 / Comp<=250）与函数长度（<=80）检查；
5. 无效导入、死引用与全仓库 Python 语法检查；
6. 禁止依赖（langgraph / jiwer / funasr / 外部 CI）及开源许可证台账检查；
7. 前端 TypeScript 类型检查、ESLint 与单元测试；
8. Alembic 升级、降级及空库初始化验证（仅操作独立测试库）；
9. 后端 pytest 全量回归测试。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
EXCEPTIONS_FILE = REPO_ROOT / "scripts" / "quality_gate_exceptions.json"

FORBIDDEN_NAME_RE = re.compile(
    r"(^|[/_.-])(phase\d*|p[0-7]|p2p3|p4p5|0[1-9]|new|old|final|temp|tmp|optimized|part\d+)([/_.-]|$)",
    re.IGNORECASE,
)
FORBIDDEN_DEPS = ("langgraph", "jiwer", "funasr")
FORBIDDEN_LEGACY_IMPORTS = ("app.features", "app.shared", "app.models")


def _venv_bin(name: str) -> str:
    candidate = BACKEND_DIR / ".venv" / "bin" / name
    return str(candidate) if candidate.exists() else name


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> tuple[bool, str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(cmd, cwd=str(cwd), env=merged_env, capture_output=True, text=True)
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
    return ok, out or "Ruff 检查通过（含 C901 复杂度 <= 15）"


def check_import_linter() -> tuple[bool, str]:
    lint_imports = _venv_bin("lint-imports")
    ok, out = _run([lint_imports], cwd=BACKEND_DIR)
    return ok, out


def check_circular_dependencies() -> tuple[bool, str]:
    """基于 AST 检测后端模块间循环依赖与前端源码文件循环导入。"""
    errors: list[str] = []

    # 1. 后端模块级依赖图
    mod_graph: dict[str, set[str]] = defaultdict(set)
    for py_file in (BACKEND_DIR / "app" / "modules").rglob("*.py"):
        rel_parts = py_file.relative_to(BACKEND_DIR / "app" / "modules").parts
        src_mod = rel_parts[0]
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.modules."):
                dst_mod = node.module.split(".")[2]
                if dst_mod != src_mod:
                    mod_graph[src_mod].add(dst_mod)

    visited: set[str] = set()
    stack: list[str] = []

    def dfs(node: str) -> None:
        visited.add(node)
        stack.append(node)
        for nxt in sorted(mod_graph.get(node, set())):
            if nxt in stack:
                cycle = " -> ".join(stack[stack.index(nxt) :] + [nxt])
                errors.append(f"后端循环依赖: {cycle}")
            elif nxt not in visited:
                dfs(nxt)
        stack.pop()

    for m in sorted(mod_graph.keys()):
        if m not in visited:
            dfs(m)

    # 2. 前端 @/ 导入文件级循环依赖检测
    fe_graph: dict[str, set[str]] = defaultdict(set)
    import_re = re.compile(r"""from\s+['"](@/[^'"]+)['"]""")
    src_root = FRONTEND_DIR / "src"
    for ts_file in list(src_root.rglob("*.ts")) + list(src_root.rglob("*.tsx")):
        src_key = ts_file.relative_to(src_root).with_suffix("").as_posix()
        text = ts_file.read_text(encoding="utf-8", errors="ignore")
        for match in import_re.finditer(text):
            target = match.group(1)[2:]
            if target != src_key:
                fe_graph[src_key].add(target)

    fe_visited: set[str] = set()
    fe_stack: list[str] = []

    def fe_dfs(node: str) -> None:
        fe_visited.add(node)
        fe_stack.append(node)
        for nxt in sorted(fe_graph.get(node, set())):
            if nxt in fe_stack:
                cycle = " -> ".join(fe_stack[fe_stack.index(nxt) :] + [nxt])
                errors.append(f"前端循环依赖: {cycle}")
            elif nxt not in fe_visited and nxt in fe_graph:
                fe_dfs(nxt)
        fe_stack.pop()

    for k in sorted(fe_graph.keys()):
        if k not in fe_visited:
            fe_dfs(k)

    if errors:
        return False, "\n".join(errors)
    return True, f"前后端循环依赖检查通过（后端模块 {len(mod_graph)} 个，前端节点 {len(fe_graph)} 个）"


def check_naming_and_size() -> tuple[bool, str]:
    exc = _load_exceptions()
    naming_exc = set(exc.get("naming_exceptions", []))
    loc_exc = set(exc.get("loc_exceptions", {}).keys())
    fn_exc_prefixes = tuple(exc.get("function_length_exceptions", {}).keys())

    violations: list[str] = []
    for rel in _git_files():
        full = REPO_ROOT / rel
        if not full.is_file():
            continue
        is_formal = rel.startswith(("backend/app/", "backend/alembic/versions/", "backend/tests/", "frontend/src/", "scripts/"))
        if is_formal and rel not in naming_exc:
            if FORBIDDEN_NAME_RE.search(full.name):
                violations.append(f"[命名违规] {rel}")

        lines = len(full.read_text(encoding="utf-8", errors="ignore").splitlines())
        if rel not in loc_exc:
            if rel.startswith("backend/app/") and rel.endswith(".py") and lines > 400:
                violations.append(f"[Python 超 400 行] {rel} ({lines} 行)")
            elif rel.startswith("frontend/src/pages/") and full.name == "index.tsx" and lines > 300:
                violations.append(f"[React 页面超 300 行] {rel} ({lines} 行)")
            elif rel.startswith("frontend/src/") and rel.endswith(".tsx") and full.name != "index.tsx" and lines > 250:
                violations.append(f"[React 组件超 250 行] {rel} ({lines} 行)")

        if rel.startswith("backend/app/") and rel.endswith(".py") and not rel.startswith(fn_exc_prefixes):
            tree = ast.parse(full.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_len = (node.end_lineno or node.lineno) - node.lineno + 1
                    if fn_len > 80:
                        violations.append(f"[函数超 80 行] {rel}:{node.lineno} {node.name} ({fn_len} 行)")

    if violations:
        return False, "\n".join(violations)
    return True, "文件命名、物理行数与函数长度检查全部通过"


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
        if rel != "scripts/quality_gate.py":
            for bad in FORBIDDEN_LEGACY_IMPORTS:
                if f"from {bad}" in text or f"import {bad}" in text:
                    errors.append(f"[失效旧架构导入] {rel} 引用了 {bad}")
    if errors:
        return False, "\n".join(errors)
    return True, "全仓库 Python 语法与失效旧架构导入检查通过"


def check_forbidden_deps_and_licenses() -> tuple[bool, str]:
    errors: list[str] = []
    req_text = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8").lower()
    for dep in FORBIDDEN_DEPS:
        if dep in req_text:
            # 忽略注释行中的说明
            active_lines = [ln for ln in req_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            if any(dep in ln for ln in active_lines):
                errors.append(f"[禁止依赖] backend/requirements.txt 包含 {dep}")

    for notice_path in (REPO_ROOT / "THIRD_PARTY_NOTICES.md", REPO_ROOT / "docs" / "source-migration-matrix.md"):
        if not notice_path.is_file():
            errors.append(f"[缺少合规台账] {notice_path.relative_to(REPO_ROOT)}")

    if (BACKEND_DIR / "app" / "modules" / "ai_evaluation").exists():
        errors.append("[禁止能力残留] backend/app/modules/ai_evaluation 仍存在")
    if (FRONTEND_DIR / "src" / "pages" / "AiEvaluation").exists():
        errors.append("[禁止能力残留] frontend/src/pages/AiEvaluation 仍存在")

    if errors:
        return False, "\n".join(errors)
    return True, "禁止依赖、违禁能力与开源许可证台账检查通过"


def check_frontend() -> tuple[bool, str]:
    if not (FRONTEND_DIR / "node_modules").exists():
        return False, "frontend/node_modules 不存在，请先在 frontend 目录执行 npm ci"
    for cmd_label, cmd in (
        ("typecheck", ["npm", "run", "typecheck"]),
        ("lint", ["npm", "run", "lint"]),
        ("test", ["npm", "test"]),
    ):
        ok, out = _run(cmd, cwd=FRONTEND_DIR)
        if not ok:
            return False, f"前端 {cmd_label} 失败：\n{out}"
    return True, "前端 TypeScript、ESLint 与单元测试全部通过"


def check_alembic_roundtrip() -> tuple[bool, str]:
    """在独立测试库上验证：空库初始化 -> upgrade head -> downgrade -1 -> upgrade head。"""
    py = _venv_bin("python")
    db_url = os.getenv(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test",
    )
    env = {
        "DATABASE_URL": db_url,
        "ENVIRONMENT": "test",
        "SECRET_KEY": "test-v2-secret-key-at-least-32-characters-long",
    }
    script = (
        "from sqlalchemy import create_engine, text; "
        f"e = create_engine({db_url!r}); "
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
    py = _venv_bin("python")
    ok, out = _run([py, "-m", "pytest", "tests/", "-q"], cwd=BACKEND_DIR)
    return ok, out


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Test-Project V2 本地工程质量门禁")
    parser.add_argument("--fast", action="store_true", help="仅运行静态、架构与命名门禁（跳过数据库迁移与 pytest）")
    args = parser.parse_args()

    checks = [
        ("1. Ruff 静态检查与复杂度", check_ruff),
        ("2. Import Linter 架构边界", check_import_linter),
        ("3. 前后端循环依赖检查", check_circular_dependencies),
        ("4. 命名、行数与函数长度", check_naming_and_size),
        ("5. 语法与失效导入检查", check_dead_imports_and_syntax),
        ("6. 禁止依赖与许可证台账", check_forbidden_deps_and_licenses),
        ("7. 前端 TS/ESLint/单测", check_frontend),
    ]
    if not args.fast:
        checks.extend(
            [
                ("8. Alembic 升降级与空库初始化", check_alembic_roundtrip),
                ("9. 后端 pytest 全量回归", check_pytest),
            ]
        )

    failed = 0
    for title, fn in checks:
        ok, msg = fn()
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {title}")
        if not ok:
            failed += 1
            print(f"  {msg}\n")
        else:
            first_line = msg.splitlines()[-1] if msg else "OK"
            print(f"  {first_line}")

    if failed:
        print(f"\n质量门禁未通过：{failed} 项失败。")
        return 1
    print(f"\n全部 {len(checks)} 项本地工程质量门禁全部通过！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
