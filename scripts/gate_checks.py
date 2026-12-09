"""本地工程质量门禁规则校验核心模块。

提供命名规范、文件行数、函数长度、循环依赖、失效豁免与 OpenAPI 契约一致性校验，
支持单测直接注入自定义文件路径或源码内容验证门禁拦截能力。
"""
from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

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
FORBIDDEN_LEGACY_IMPORTS = ("app.features", "app.shared", "app.models", "app.modules.local_execution")


def validate_formal_path_name(rel_path: str) -> list[str]:
    """校验正式源码文件与目录名称是否包含禁止词或中英文混杂。"""
    if not rel_path.startswith(FORMAL_PREFIXES):
        return []
    violations: list[str] = []
    path = Path(rel_path)
    if FORBIDDEN_NAME_RE.search(path.name):
        violations.append(f"[命名违规-禁止片段] {rel_path}")
    if CJK_RE.search(path.name):
        violations.append(f"[命名违规-中文文件名] {rel_path}")
    for parent_part in path.parts[:-1]:
        if FORBIDDEN_NAME_RE.search(parent_part) or CJK_RE.search(parent_part):
            violations.append(f"[目录命名违规] {rel_path} (目录: {parent_part})")
            break
    return violations


def classify_file_line_limit(rel_path: str) -> tuple[str, int] | None:
    """根据文件路径判定其物理行数上限。"""
    name = Path(rel_path).name
    if rel_path.startswith("backend/app/") and rel_path.endswith(".py"):
        return ("Python 业务文件", 400)
    if rel_path.startswith("scripts/") and rel_path.endswith(".py"):
        return ("Python 运维脚本", 400)
    if rel_path.startswith("backend/tests/") and rel_path.endswith(".py"):
        return ("Python 测试文件", 500)
    if rel_path.startswith("frontend/src/"):
        if rel_path.endswith(".tsx"):
            if (name == "index.tsx" and "/pages/" in rel_path) or name.endswith("Page.tsx"):
                return ("React 页面", 300)
            return ("React 组件", 250)
        if rel_path.endswith(".ts") and not rel_path.endswith(".d.ts"):
            if "/hooks/" in rel_path or name.startswith("use"):
                return ("TypeScript Hook", 200)
            return ("TypeScript 业务服务", 300)
    return None


def validate_python_function_lengths(rel_path: str, source: str, max_lines: int = 80) -> list[str]:
    """检查单个 Python 源码文件中是否存在超过上限的函数。"""
    violations: list[str] = []
    tree = ast.parse(source, filename=rel_path)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_len = (node.end_lineno or node.lineno) - node.lineno + 1
            if fn_len > max_lines:
                violations.append(f"[函数超 {max_lines} 行] {rel_path}:{node.lineno} {node.name} ({fn_len} 行)")
    return violations


def validate_exceptions_registry(repo_root: Path, exc_data: dict[str, Any]) -> list[str]:
    """校验质量门禁例外配置中不存在已失效的路径。"""
    errors: list[str] = []
    for rel in exc_data.get("naming_exceptions", []):
        if not (repo_root / rel).exists():
            errors.append(f"[失效命名豁免] {rel}")
    for section, label in (
        ("loc_exceptions", "失效行数豁免"),
        ("function_length_exceptions", "失效函数长度豁免"),
    ):
        for rel in exc_data.get(section, {}).keys():
            if not (repo_root / rel).exists():
                errors.append(f"[{label}] {rel}")
    return errors


def detect_backend_module_cycles(modules_dir: Path) -> tuple[list[str], int]:
    """基于 AST 检测 backend/app/modules 下的跨模块循环依赖。"""
    mod_graph: dict[str, set[str]] = defaultdict(set)
    for py_file in modules_dir.rglob("*.py"):
        src_mod = py_file.relative_to(modules_dir).parts[0]
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.modules."):
                dst_mod = node.module.split(".")[2]
                if dst_mod != src_mod:
                    mod_graph[src_mod].add(dst_mod)
    return _find_cycles(mod_graph, "后端循环依赖"), len(mod_graph)


def detect_frontend_cycles(src_root: Path) -> tuple[list[str], int]:
    """检测 frontend/src 下 @/ 绝对导入形成的文件级循环依赖。"""
    fe_graph: dict[str, set[str]] = defaultdict(set)
    import_re = re.compile(r"""from\s+['"](@/[^'"]+)['"]""")
    for ts_file in list(src_root.rglob("*.ts")) + list(src_root.rglob("*.tsx")):
        src_key = ts_file.relative_to(src_root).with_suffix("").as_posix()
        text = ts_file.read_text(encoding="utf-8", errors="ignore")
        for match in import_re.finditer(text):
            target = match.group(1)[2:]
            if target != src_key:
                fe_graph[src_key].add(target)
    return _find_cycles(fe_graph, "前端循环依赖"), len(fe_graph)


def _find_cycles(graph: dict[str, set[str]], prefix: str) -> list[str]:
    errors: list[str] = []
    visited: set[str] = set()
    stack: list[str] = []

    def dfs(node: str) -> None:
        visited.add(node)
        stack.append(node)
        for nxt in sorted(graph.get(node, set())):
            if nxt in stack:
                cycle = " -> ".join(stack[stack.index(nxt) :] + [nxt])
                errors.append(f"{prefix}: {cycle}")
            elif nxt not in visited and nxt in graph:
                dfs(nxt)
        stack.pop()

    for key in sorted(graph.keys()):
        if key not in visited:
            dfs(key)
    return errors


def compare_openapi_specs(live_spec: dict[str, Any], frontend_spec_path: Path) -> list[str]:
    """比对后端实时 OpenAPI 与前端 frontend/openapi.json 的路径和方法集合。"""
    if not frontend_spec_path.is_file():
        return [f"[缺少契约文件] {frontend_spec_path}"]
    fe_spec = json.loads(frontend_spec_path.read_text(encoding="utf-8"))
    live_paths = live_spec.get("paths", {})
    fe_paths = fe_spec.get("paths", {})
    diffs: list[str] = []
    for path in sorted(set(live_paths) - set(fe_paths)):
        diffs.append(f"[OpenAPI 缺失路径] 前端 openapi.json 缺少 {path}")
    for path in sorted(set(fe_paths) - set(live_paths)):
        diffs.append(f"[OpenAPI 冗余路径] 前端 openapi.json 存在已移除路径 {path}")
    for path in sorted(set(live_paths) & set(fe_paths)):
        live_methods = {m.lower() for m in live_paths[path].keys() if m.lower() in {"get", "post", "put", "patch", "delete"}}
        fe_methods = {m.lower() for m in fe_paths[path].keys() if m.lower() in {"get", "post", "put", "patch", "delete"}}
        if live_methods != fe_methods:
            diffs.append(f"[OpenAPI 方法不一致] {path}: 后端={sorted(live_methods)} 前端={sorted(fe_methods)}")
    return diffs


def validate_alembic_revisions(versions_dir: Path, max_length: int = 32) -> list[str]:
    """校验 Alembic 迁移版本号长度（<=32）、唯一性、依赖完整性与单 head 约束。"""
    if not versions_dir.is_dir():
        return [f"[缺少迁移目录] {versions_dir}"]

    revisions: dict[str, str] = {}
    down_refs: list[tuple[str, str]] = []
    errors: list[str] = []

    for py_file in sorted(versions_dir.glob("*.py")):
        if py_file.name == "__init__.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rev: str | None = None
        down: str | tuple[str, ...] | None = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "revision":
                        rev = ast.literal_eval(node.value)
                    elif isinstance(target, ast.Name) and target.id == "down_revision":
                        down = ast.literal_eval(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                if node.target.id == "revision":
                    rev = ast.literal_eval(node.value)
                elif node.target.id == "down_revision":
                    down = ast.literal_eval(node.value)

        if not isinstance(rev, str) or not rev.strip():
            errors.append(f"[Alembic 缺少 revision] {py_file.name}")
            continue
        if len(rev) > max_length:
            errors.append(f"[Alembic revision 超 {max_length} 字符] {py_file.name}: {rev!r} ({len(rev)} 字符)")
        if rev in revisions:
            errors.append(f"[Alembic revision 重复] {rev!r} 同时存在于 {revisions[rev]} 与 {py_file.name}")
        else:
            revisions[rev] = py_file.name

        if isinstance(down, str):
            down_refs.append((py_file.name, down))
        elif isinstance(down, (tuple, list)):
            for item in down:
                if isinstance(item, str):
                    down_refs.append((py_file.name, item))

    referenced: set[str] = set()
    for fname, ref in down_refs:
        referenced.add(ref)
        if ref not in revisions:
            errors.append(f"[Alembic down_revision 悬空] {fname} 引用了不存在的 {ref!r}")

    heads = sorted(set(revisions.keys()) - referenced)
    if len(heads) != 1:
        errors.append(f"[Alembic 非单一 head] 当前 heads={heads}")
    return errors
