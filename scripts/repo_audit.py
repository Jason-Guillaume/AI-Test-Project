#!/usr/bin/env python3
"""全仓库工程质量静态审计脚本。

用于生成整改前（baseline）与整改后（final）机器可读 JSON 审计报告，
使用统一规则扫描 Git 跟踪的所有正式源码、测试、迁移与配置文件。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"

FORBIDDEN_NAME_RE = re.compile(
    r"(^|[/_.-])(phase\d*|p[0-7]|p2p3|p4p5|0[1-9]|000[1-9]|new|old|final|temp|tmp|optimized|part\d+|refactor)([/_.-]|$)",
    re.IGNORECASE,
)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
FORMAL_PREFIXES = (
    "backend/app/",
    "backend/alembic/versions/",
    "backend/tests/",
    "frontend/src/",
    "scripts/",
)


def _run(cmd: list[str], cwd: Path = REPO_ROOT) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def _venv_bin(name: str) -> str:
    candidate = BACKEND_DIR / ".venv" / "bin" / name
    return str(candidate) if candidate.exists() else name


def _git_files() -> list[str]:
    code, out, err = _run(["git", "-c", "core.quotepath=false", "ls-files"])
    if code != 0:
        raise RuntimeError(f"git ls-files 失败: {err}")
    return [line for line in out.splitlines() if line.strip()]


def _classify_frontend_file(rel: str) -> tuple[str, int] | None:
    if not rel.startswith("frontend/src/"):
        return None
    if rel == "frontend/src/api/schema.d.ts":
        return None
    name = Path(rel).name
    if rel.endswith(".tsx"):
        if name == "index.tsx" and "/pages/" in rel or name.endswith("Page.tsx"):
            return ("react_page", 300)
        return ("react_component", 250)
    if rel.endswith(".ts") and not rel.endswith(".d.ts"):
        if "/hooks/" in rel or name.startswith("use"):
            return ("ts_hook", 200)
        return ("ts_service", 300)
    return None


def _scan_files_and_sizes(files: list[str]) -> dict[str, Any]:
    lang_counts: Counter[str] = Counter()
    oversize_py: list[dict[str, Any]] = []
    oversize_scripts: list[dict[str, Any]] = []
    oversize_tests: list[dict[str, Any]] = []
    oversize_fe: list[dict[str, Any]] = []
    oversize_fns: list[dict[str, Any]] = []
    naming_files: list[dict[str, str]] = []
    naming_dirs: set[str] = set()
    syntax_errors: list[str] = []

    for rel in files:
        full = REPO_ROOT / rel
        if not full.is_file():
            continue
        ext = full.suffix.lower() or "(no_ext)"
        lang_counts[ext] += 1

        if rel.startswith(FORMAL_PREFIXES):
            fname = full.name
            reasons = []
            if FORBIDDEN_NAME_RE.search(fname):
                reasons.append("forbidden_token")
            if CJK_RE.search(fname):
                reasons.append("cjk_filename")
            if reasons:
                naming_files.append({"path": rel, "reasons": ",".join(reasons)})
            for part in Path(rel).parts[:-1]:
                if FORBIDDEN_NAME_RE.search(part) or CJK_RE.search(part):
                    naming_dirs.add(part)

        text = full.read_text(encoding="utf-8", errors="ignore")
        lines = len(text.splitlines())

        if rel.startswith("backend/app/") and rel.endswith(".py"):
            if lines > 400:
                oversize_py.append({"path": rel, "lines": lines, "limit": 400})
        elif rel.startswith("scripts/") and rel.endswith(".py"):
            if lines > 400:
                oversize_scripts.append({"path": rel, "lines": lines, "limit": 400})
        elif rel.startswith("backend/tests/") and rel.endswith(".py"):
            if lines > 500:
                oversize_tests.append({"path": rel, "lines": lines, "limit": 500})
        else:
            fe_rule = _classify_frontend_file(rel)
            if fe_rule and lines > fe_rule[1]:
                oversize_fe.append({"path": rel, "kind": fe_rule[0], "lines": lines, "limit": fe_rule[1]})

        if rel.startswith(("backend/app/", "scripts/")) and rel.endswith(".py"):
            try:
                tree = ast.parse(text, filename=rel)
            except SyntaxError as exc:
                syntax_errors.append(f"{rel}:{exc.lineno} {exc.msg}")
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_len = (node.end_lineno or node.lineno) - node.lineno + 1
                    if fn_len > 80:
                        oversize_fns.append(
                            {"path": rel, "line": node.lineno, "name": node.name, "lines": fn_len, "limit": 80}
                        )

    oversize_py.sort(key=lambda x: -x["lines"])
    oversize_tests.sort(key=lambda x: -x["lines"])
    oversize_fe.sort(key=lambda x: -x["lines"])
    oversize_fns.sort(key=lambda x: -x["lines"])
    return {
        "total_files": len(files),
        "files_by_extension": dict(lang_counts.most_common()),
        "oversize_python_app": oversize_py,
        "oversize_python_scripts": oversize_scripts,
        "oversize_python_tests": oversize_tests,
        "oversize_frontend": oversize_fe,
        "oversize_functions": oversize_fns,
        "naming_violation_files": naming_files,
        "naming_violation_dirs": sorted(naming_dirs),
        "syntax_errors": syntax_errors,
    }


def _scan_ruff() -> dict[str, Any]:
    ruff = _venv_bin("ruff")
    _, out_all, _ = _run([ruff, "check", "app", "tests", "--output-format", "json"], cwd=BACKEND_DIR)
    try:
        items = json.loads(out_all) if out_all.strip() else []
    except json.JSONDecodeError:
        items = []
    by_code = Counter(item.get("code", "UNKNOWN") for item in items)

    # 无豁免扫描 C901 真实复杂度违规
    _, out_c901, _ = _run(
        [ruff, "check", "app", "--isolated", "--select", "C901", "--config", "lint.mccabe.max-complexity=15", "--output-format", "json"],
        cwd=BACKEND_DIR,
    )
    try:
        c901_items = json.loads(out_c901) if out_c901.strip() else []
    except json.JSONDecodeError:
        c901_items = []
    high_cc = [
        {
            "path": str(Path(i["filename"]).relative_to(REPO_ROOT)),
            "line": i["location"]["row"],
            "message": i["message"],
        }
        for i in c901_items
    ]
    return {
        "ruff_total_errors": len(items),
        "ruff_by_code": dict(by_code.most_common()),
        "high_complexity_functions": high_cc,
    }


def _scan_exceptions() -> dict[str, Any]:
    exc_path = REPO_ROOT / "scripts" / "quality_gate_exceptions.json"
    if not exc_path.is_file():
        return {"missing_file": True}
    data = json.loads(exc_path.read_text(encoding="utf-8"))
    stale: list[str] = []
    for rel in data.get("naming_exceptions", []):
        if not (REPO_ROOT / rel).exists():
            stale.append(rel)
    for section in ("loc_exceptions", "function_length_exceptions"):
        for rel in data.get(section, {}).keys():
            if not (REPO_ROOT / rel).exists():
                stale.append(rel)
    return {
        "naming_exception_count": len(data.get("naming_exceptions", [])),
        "loc_exception_count": len(data.get("loc_exceptions", {})),
        "function_length_exception_count": len(data.get("function_length_exceptions", {})),
        "stale_exceptions": sorted(set(stale)),
    }


def _scan_cycles() -> dict[str, Any]:
    mod_graph: dict[str, set[str]] = defaultdict(set)
    for py_file in (BACKEND_DIR / "app" / "modules").rglob("*.py"):
        src_mod = py_file.relative_to(BACKEND_DIR / "app" / "modules").parts[0]
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.modules."):
                dst_mod = node.module.split(".")[2]
                if dst_mod != src_mod:
                    mod_graph[src_mod].add(dst_mod)
    cycles: list[str] = []
    visited: set[str] = set()
    stack: list[str] = []

    def dfs(node: str) -> None:
        visited.add(node)
        stack.append(node)
        for nxt in sorted(mod_graph.get(node, set())):
            if nxt in stack:
                cycles.append(" -> ".join(stack[stack.index(nxt) :] + [nxt]))
            elif nxt not in visited:
                dfs(nxt)
        stack.pop()

    for m in sorted(mod_graph):
        if m not in visited:
            dfs(m)
    return {"backend_module_cycles": cycles, "backend_module_edges": {k: sorted(v) for k, v in sorted(mod_graph.items())}}


def run_audit() -> dict[str, Any]:
    _, commit, _ = _run(["git", "rev-parse", "HEAD"])
    _, branch, _ = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    files = _git_files()
    file_stats = _scan_files_and_sizes(files)
    ruff_stats = _scan_ruff()
    exc_stats = _scan_exceptions()
    cycle_stats = _scan_cycles()
    alembic_files = sorted(f for f in files if f.startswith("backend/alembic/versions/") and f.endswith(".py"))

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "git_commit": commit.strip(),
        "git_branch": branch.strip(),
        "summary": {
            "total_files": file_stats["total_files"],
            "oversize_python_app_count": len(file_stats["oversize_python_app"]),
            "oversize_python_scripts_count": len(file_stats["oversize_python_scripts"]),
            "oversize_python_tests_count": len(file_stats["oversize_python_tests"]),
            "oversize_frontend_count": len(file_stats["oversize_frontend"]),
            "oversize_functions_count": len(file_stats["oversize_functions"]),
            "high_complexity_count": len(ruff_stats["high_complexity_functions"]),
            "naming_violation_files_count": len(file_stats["naming_violation_files"]),
            "naming_violation_dirs_count": len(file_stats["naming_violation_dirs"]),
            "ruff_total_errors": ruff_stats["ruff_total_errors"],
            "backend_cycles_count": len(cycle_stats["backend_module_cycles"]),
            "stale_exceptions_count": len(exc_stats.get("stale_exceptions", [])),
        },
        "file_stats": file_stats,
        "ruff_stats": ruff_stats,
        "exceptions_stats": exc_stats,
        "cycles_stats": cycle_stats,
        "alembic_migrations": alembic_files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="全仓库静态审计报告生成器")
    parser.add_argument("--output", required=True, help="输出 JSON 路径")
    args = parser.parse_args()
    report = run_audit()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
