"""可信本地 Runner 启动预检与按锁文件哈希缓存的依赖环境准备（CI-1）。"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.storage import get_storage_root
from app.modules.automation.reporters import find_allure_cli


def _probe_binary(name: str, executable: str | None, args: list[str]) -> dict[str, Any]:
    if not executable:
        return {"name": name, "ok": False, "path": "", "version": "", "detail": f"未找到 {name} 可执行文件"}
    try:
        proc = subprocess.run([executable, *args], capture_output=True, text=True, timeout=15, check=False)
        out = (proc.stdout or proc.stderr or "").strip()
        first_line = out.splitlines()[0] if out else ""
        return {
            "name": name,
            "ok": proc.returncode == 0,
            "path": executable,
            "version": first_line[:160],
            "detail": "" if proc.returncode == 0 else f"返回码 {proc.returncode}",
        }
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "ok": False, "path": executable, "version": "", "detail": str(exc)}


def run_runner_preflight() -> dict[str, Any]:
    """执行 Runner 依赖预检：校验 Git、Python、pytest、allure-pytest、Java 与 Allure 2 CLI。"""
    py_bin = sys.executable
    git_bin = shutil.which("git")
    java_bin = shutil.which("java")
    allure_bin = find_allure_cli()

    checks = [
        _probe_binary("git", git_bin, ["--version"]),
        _probe_binary("python", py_bin, ["--version"]),
        _probe_binary("pytest", py_bin, ["-m", "pytest", "--version"]),
        _probe_binary("allure-pytest", py_bin, ["-c", "import allure_pytest; print(getattr(allure_pytest, '__file__', 'ok'))"]),
        _probe_binary("java", java_bin, ["-version"]),
        _probe_binary("allure", allure_bin, ["--version"]),
    ]

    storage_root = get_storage_root()
    storage_ok = storage_root.exists() and os.access(storage_root, os.W_OK)
    checks.append(
        {
            "name": "storage_root",
            "ok": storage_ok,
            "path": str(storage_root),
            "version": "",
            "detail": "" if storage_ok else "产物存储目录不可写",
        }
    )

    missing = [c["name"] for c in checks if not c["ok"]]
    versions = {c["name"]: c["version"] for c in checks if c["ok"] and c["version"]}
    return {
        "ready": len(missing) == 0,
        "missing": missing,
        "versions": versions,
        "checks": checks,
    }


def prepare_cached_venv_env(run_dir: Path, runtime_cfg: dict[str, Any]) -> dict[str, str]:
    """按锁文件（requirements.txt）哈希在受控缓存目录构建隔离虚拟环境，严禁污染 API 进程全局依赖。"""
    if not runtime_cfg.get("auto_install_requirements"):
        return {}
    req_rel = str(runtime_cfg.get("requirements_file") or "requirements.txt").strip()
    req_path = (run_dir / req_rel).resolve()
    if not req_path.is_relative_to(run_dir.resolve()) or not req_path.is_file():
        return {}

    lock_hash = hashlib.sha256(req_path.read_bytes()).hexdigest()[:16]
    cache_root = Path(
        settings.PIPELINE_VENV_CACHE_ROOT or str(Path(tempfile.gettempdir()) / "atp_venv_cache")
    ).resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    venv_dir = (cache_root / f"venv_{lock_hash}").resolve()
    marker = venv_dir / ".installed"
    venv_bin = venv_dir / "bin"
    venv_py = venv_bin / "python"

    if not marker.exists():
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True, timeout=120, capture_output=True)
        subprocess.run(
            [str(venv_py), "-m", "pip", "install", "--no-cache-dir", "-r", str(req_path)],
            check=True,
            timeout=600,
            capture_output=True,
        )
        marker.write_text(lock_hash, encoding="utf-8")

    return {
        "VIRTUAL_ENV": str(venv_dir),
        "PATH": f"{venv_bin}:{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
    }
