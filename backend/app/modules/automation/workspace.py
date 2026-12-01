"""授权本地项目管理、安全目录边界检查、项目栈自动识别与受控 Git CLI 工作区管理。

安全红线：
1. 严禁路径穿越与符号链接逃逸；
2. 所有 Git CLI 操作使用参数列表 subprocess.run(..., shell=False)，严禁命令注入；
3. 支持每次执行创建独立临时运行目录，保护原始工作区。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from app.core.errors import AppError


def get_allowed_workspace_roots() -> list[Path]:
    """返回授权本地项目根目录白名单。"""
    raw = os.getenv("LOCAL_WORKSPACE_ALLOWED_ROOTS", "").strip()
    roots: list[Path] = []
    if raw:
        for part in raw.split(","):
            p = part.strip()
            if p:
                roots.append(Path(p).expanduser().resolve())
    else:
        # 默认允许当前工作区与系统受控临时目录
        roots.append(Path.cwd().resolve())
        roots.append(Path(tempfile.gettempdir()).resolve())
    return roots


def validate_authorized_path(raw_path: str, *, must_exist: bool = True) -> Path:
    """校验路径是否在授权工作区边界内，并检查符号链接逃逸。"""
    if not raw_path or "\x00" in raw_path:
        raise AppError(400, "INVALID_WORKSPACE_PATH", "无效的本地项目路径")

    candidate = Path(raw_path).expanduser()
    # 拒绝包含未规范化穿越的恶意输入并解析真实符号链接目标
    resolved = candidate.resolve()

    if must_exist and not resolved.exists():
        raise AppError(400, "WORKSPACE_NOT_FOUND", f"本地项目目录不存在：{raw_path}")
    if must_exist and not resolved.is_dir():
        raise AppError(400, "WORKSPACE_NOT_DIR", f"指定路径不是目录：{raw_path}")

    allowed_roots = get_allowed_workspace_roots()
    if not any(_is_subpath(resolved, root) for root in allowed_roots):
        raise AppError(
            403,
            "WORKSPACE_OUT_OF_BOUNDS",
            f"目录 {resolved} 不在平台授权本地工作区白名单内",
        )
    return resolved


def validate_subpath_within_workspace(workspace_root: Path, relative_subpath: str) -> Path:
    """校验子路径（含符号链接）严格位于 workspace_root 内部，防止路径穿越与符号链接逃逸。"""
    if not relative_subpath:
        return workspace_root
    if "\x00" in relative_subpath or Path(relative_subpath).is_absolute():
        raise AppError(400, "INVALID_SUBPATH", f"不允许绝对路径或非法字符：{relative_subpath}")

    joined = workspace_root / relative_subpath
    # 逐级检查符号链接不能指向工作区外
    current = workspace_root
    for part in Path(relative_subpath).parts:
        if part in {"", "."}:
            continue
        if part == "..":
            raise AppError(400, "PATH_TRAVERSAL_BLOCKED", f"检测到路径穿越：{relative_subpath}")
        current = current / part
        if current.is_symlink():
            target = current.resolve()
            if not _is_subpath(target, workspace_root):
                raise AppError(403, "SYMLINK_ESCAPE_BLOCKED", f"检测到符号链接逃逸：{relative_subpath}")

    resolved = joined.resolve()
    if not _is_subpath(resolved, workspace_root):
        raise AppError(403, "PATH_TRAVERSAL_BLOCKED", f"路径越界：{relative_subpath}")
    return resolved


def _is_subpath(target: Path, parent: Path) -> bool:
    try:
        target.relative_to(parent)
        return True
    except ValueError:
        return False


def detect_project_profile(root: Path) -> dict[str, Any]:
    """自动识别本地项目的语言、依赖、构建配置与测试框架。"""
    languages: list[str] = []
    build_configs: list[str] = []
    test_frameworks: list[str] = []
    dependencies: list[str] = []

    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists() or (root / "setup.py").exists():
        languages.append("python")
        if (root / "pyproject.toml").exists():
            build_configs.append("pyproject.toml")
        if (root / "requirements.txt").exists():
            build_configs.append("requirements.txt")
            try:
                lines = (root / "requirements.txt").read_text(encoding="utf-8", errors="ignore").splitlines()
                dependencies.extend(
                    ln.strip().split("==")[0].split(">=")[0]
                    for ln in lines
                    if ln.strip() and not ln.strip().startswith("#")
                )
            except OSError:
                pass
        if (root / "pytest.ini").exists() or any(root.glob("test_*.py")) or (root / "tests").is_dir():
            test_frameworks.append("pytest")

    if (root / "package.json").exists():
        languages.append("javascript/typescript")
        build_configs.append("package.json")
        try:
            pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
            all_deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            dependencies.extend(list(all_deps.keys())[:30])
            for fw in ("vitest", "jest", "playwright", "cypress"):
                if fw in all_deps:
                    test_frameworks.append(fw)
        except Exception:  # noqa: BLE001
            pass

    if (root / "go.mod").exists():
        languages.append("go")
        build_configs.append("go.mod")
        test_frameworks.append("go-test")

    if (root / "pom.xml").exists():
        languages.append("java")
        build_configs.append("pom.xml")
        test_frameworks.append("maven")

    for cfg in ("Taskfile.yml", "Taskfile.yaml", "Makefile", "Dockerfile"):
        if (root / cfg).exists():
            build_configs.append(cfg)

    is_git = (root / ".git").exists()
    git_info = get_git_workspace_status(root) if is_git else {"is_git_repo": False}

    return {
        "languages": sorted(set(languages)),
        "build_configs": sorted(set(build_configs)),
        "test_frameworks": sorted(set(test_frameworks)),
        "dependencies": sorted(set(dependencies))[:50],
        "git": git_info,
    }


def _run_git(root: Path, args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_git_workspace_status(root: Path) -> dict[str, Any]:
    """通过受控 Git CLI 获取本地仓库当前分支、HEAD 提交与分支列表。"""
    if not (root / ".git").exists():
        return {"is_git_repo": False, "current_branch": "", "head_commit": "", "branches": [], "dirty": False}

    branch_res = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    head_res = _run_git(root, ["rev-parse", "--short", "HEAD"])
    branches_res = _run_git(root, ["for-each-ref", "--format=%(refname:short)", "refs/heads/"])
    status_res = _run_git(root, ["status", "--porcelain"])

    branches = [b.strip() for b in branches_res.stdout.splitlines() if b.strip()] if branches_res.returncode == 0 else []
    return {
        "is_git_repo": True,
        "current_branch": branch_res.stdout.strip() if branch_res.returncode == 0 else "",
        "head_commit": head_res.stdout.strip() if head_res.returncode == 0 else "",
        "branches": branches,
        "dirty": bool(status_res.stdout.strip()) if status_res.returncode == 0 else False,
    }


def checkout_git_branch(root: Path, branch: str) -> dict[str, Any]:
    """受控切换本地 Git 工作区分支（禁止分支名含命令行选项注入）。"""
    safe_branch = branch.strip()
    if not safe_branch or safe_branch.startswith("-") or any(ch in safe_branch for ch in (" ", ";", "|", "&", "\n")):
        raise AppError(400, "INVALID_BRANCH_NAME", f"非法分支名称：{branch}")
    if not (root / ".git").exists():
        raise AppError(400, "NOT_A_GIT_REPO", "当前本地项目目录不是 Git 仓库")

    res = _run_git(root, ["checkout", safe_branch])
    if res.returncode != 0:
        raise AppError(400, "GIT_CHECKOUT_FAILED", f"切换分支失败：{res.stderr.strip() or res.stdout.strip()}")
    return get_git_workspace_status(root)


def prepare_isolated_run_dir(source_root: Path, *, run_id: int, use_isolated_copy: bool = True) -> Path:
    """为单次流水线执行准备独立临时运行目录，避免污染源工作区。"""
    if not use_isolated_copy:
        return source_root

    base_tmp = Path(os.getenv("LOCAL_RUNNER_TEMP_ROOT", str(Path(tempfile.gettempdir()) / "atp_runner_runs"))).resolve()
    base_tmp.mkdir(parents=True, exist_ok=True)
    run_dir = base_tmp / f"run_{run_id}_{uuid.uuid4().hex[:8]}"

    def _ignore(_dir: str, names: list[str]) -> set[str]:
        return {n for n in names if n in {".venv", "node_modules", "__pycache__", ".pytest_cache"}}

    shutil.copytree(source_root, run_dir, ignore=_ignore, symlinks=False)
    return run_dir


def cleanup_isolated_run_dir(run_dir: Path, source_root: Path) -> None:
    """清理单次执行创建的临时运行目录（绝不删除原始项目目录）。"""
    if run_dir.resolve() == source_root.resolve():
        return
    if run_dir.exists():
        shutil.rmtree(run_dir, ignore_errors=True)
