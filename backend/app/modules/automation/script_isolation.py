"""脚本执行隔离能力探测。未核验的后端保持拒绝，不用测试环境开关冒充可用。"""
from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings


def isolation_capability() -> dict[str, object]:
    """返回当前进程实际能够证明的隔离级别。"""
    backend = (settings.SCRIPT_ISOLATION_BACKEND or "").strip()
    if backend == "process_fixture" and settings.ENVIRONMENT != "production":
        return {
            "enabled": True, "backend": backend, "os_proven": False, "network_denied": False,
            "reason": "进程夹具只用于受控回归，不能作为操作系统隔离证明",
        }
    if backend == "oci":
        found = bool(shutil.which("docker"))
        return {
            "enabled": False, "backend": backend, "os_proven": False, "network_denied": False,
            "reason": "已配置 OCI 后端，但本机还没有无特权、seccomp 和默认拒绝网络的核验" if found else "未找到 OCI 运行时",
        }
    return {"enabled": False, "backend": backend, "os_proven": False, "network_denied": False, "reason": "当前部署未提供已核验的隔离脚本运行环境"}


@contextmanager
def script_workspace(capability: dict[str, object], source_root: Path, source_file: Path, relative: str) -> Iterator[tuple[Path, Path]]:
    """进程夹具把单个脚本复制到新目录，避免直接以项目根作为可写工作目录。"""
    if capability.get("backend") != "process_fixture":
        yield source_root, source_file
        return
    workspace = Path(tempfile.mkdtemp(prefix="script-iso-"))
    destination = workspace / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source_file.read_bytes())
    try:
        yield workspace, destination
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
