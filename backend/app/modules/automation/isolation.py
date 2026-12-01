"""本地 Runner 安全隔离策略与受限容器启动命令构造模块（Section 7.2）。

安全约束：
1. 容器隔离模式强制最小权限：
   --rm --user 65534:65534 --read-only --cap-drop=ALL --security-opt=no-new-privileges
   --pids-limit=... --memory=... --cpus=...，离线模式强制 --network=none；
2. 仅允许挂载授权工作区目录（/workspace）与单步独立临时目录（/tmp），
   严禁 --privileged 与暴露宿主机 Docker Socket；
3. 回退到受限子进程模式时，必须明确标注 isolation_mode="restricted_subprocess"，
   且离线模式不得宣称 HTTP_PROXY 实现了操作系统级网络隔离。
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CONTAINER_IMAGE = "python:3.11-slim"
DEFAULT_PIDS_LIMIT = 128
DEFAULT_CPUS = "1.0"
DEFAULT_MEMORY_MB = 512
_FORBIDDEN_CONTAINER_TOKENS = ("--privileged", "docker.sock")


@dataclass(slots=True)
class IsolationSpec:
    """单步执行实际采用的隔离模式与网络隔离声明。"""

    isolation_mode: str  # "container" | "restricted_subprocess"
    network_isolation_level: str  # "os_namespace_none" | "proxy_env_best_effort" | "host_default"
    network_isolation_note: str
    container_image: str = ""
    container_name: str = ""
    pids_limit: int = DEFAULT_PIDS_LIMIT
    cpus: str = DEFAULT_CPUS
    memory_mb: int = DEFAULT_MEMORY_MB


def is_container_runtime_available() -> bool:
    """检测宿主机是否存在可用的 Docker CLI（避免长时间阻塞）。"""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    try:
        res = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.returncode == 0 and bool(res.stdout.strip())
    except Exception:  # noqa: BLE001
        return False


def _network_descriptor(isolation_mode: str, network_policy: str) -> tuple[str, str]:
    if network_policy == "offline":
        if isolation_mode == "container":
            return (
                "os_namespace_none",
                "受限容器已启用 --network=none，实现操作系统级网络命名空间离线隔离",
            )
        return (
            "proxy_env_best_effort",
            "受限子进程模式仅通过 HTTP_PROXY/HTTPS_PROXY 阻断常规代理出站，非操作系统级网络隔离；"
            "如需严格离线隔离请启用 container 模式（--network=none）",
        )
    return (
        "host_default",
        "未启用离线策略，沿用默认受控网络环境",
    )


def resolve_isolation_spec(
    *,
    runtime_config: dict[str, Any] | None = None,
    network_policy: str = "default",
    max_memory_mb: int | None = None,
    step_key: str = "step",
    run_id: int = 0,
) -> IsolationSpec:
    """解析并确定本次步骤执行实际使用的隔离模式与安全限制参数。"""
    cfg = runtime_config or {}
    requested = str(
        cfg.get("isolation_mode") or os.getenv("LOCAL_RUNNER_ISOLATION_MODE", "restricted_subprocess")
    ).strip().lower()
    image = str(cfg.get("container_image") or os.getenv("LOCAL_RUNNER_CONTAINER_IMAGE", DEFAULT_CONTAINER_IMAGE)).strip()
    pids_limit = max(16, int(cfg.get("pids_limit") or DEFAULT_PIDS_LIMIT))
    cpus = str(cfg.get("cpus") or DEFAULT_CPUS).strip()
    memory_mb = max(64, int(max_memory_mb or cfg.get("memory_mb") or DEFAULT_MEMORY_MB))

    use_container = False
    if requested == "container":
        if is_container_runtime_available():
            use_container = True
        else:
            logger.warning("已请求 container 隔离模式但宿主机 Docker 运行时不可用，回退至 restricted_subprocess")
    elif requested == "auto":
        use_container = is_container_runtime_available()

    actual_mode = "container" if use_container else "restricted_subprocess"
    net_level, net_note = _network_descriptor(actual_mode, network_policy)
    safe_step = "".join(ch for ch in step_key if ch.isalnum() or ch in {"_", "-"})[:20] or "step"
    cname = f"atp-run-{run_id}-{safe_step}-{uuid.uuid4().hex[:8]}" if use_container else ""

    return IsolationSpec(
        isolation_mode=actual_mode,
        network_isolation_level=net_level,
        network_isolation_note=net_note,
        container_image=image if use_container else "",
        container_name=cname,
        pids_limit=pids_limit,
        cpus=cpus,
        memory_mb=memory_mb,
    )


def create_step_temp_dir(run_id: int, step_key: str) -> Path:
    """为单步执行创建独立临时目录（容器模式下作为唯一可写 /tmp 挂载）。"""
    safe_step = "".join(ch for ch in step_key if ch.isalnum() or ch in {"_", "-"})[:24] or "step"
    base = Path(tempfile.gettempdir()) / "atp_step_tmp"
    base.mkdir(parents=True, exist_ok=True)
    tmp_dir = base / f"run_{run_id}_{safe_step}_{uuid.uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir


def cleanup_step_temp_dir(tmp_dir: Path | None) -> None:
    if tmp_dir is not None and tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)


def build_container_command(
    *,
    spec: IsolationSpec,
    workspace_root: Path,
    working_subpath: str,
    step_tmp_dir: Path,
    env: dict[str, str],
    inner_args: list[str],
    network_policy: str = "default",
) -> list[str]:
    """构造最小权限受限容器执行命令，严禁 --privileged 与 Docker Socket 挂载。"""
    rel_sub = working_subpath.strip().strip("/")
    container_workdir = f"/workspace/{rel_sub}" if rel_sub else "/workspace"

    cmd: list[str] = [
        "docker",
        "run",
        "--rm",
        "--name",
        spec.container_name,
        "--user",
        "65534:65534",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--pids-limit={spec.pids_limit}",
        f"--memory={spec.memory_mb}m",
        f"--cpus={spec.cpus}",
    ]
    if network_policy == "offline":
        cmd.append("--network=none")

    cmd.extend([
        "-v",
        f"{workspace_root.resolve()}:/workspace",
        "-v",
        f"{step_tmp_dir.resolve()}:/tmp",
        "-w",
        container_workdir,
    ])

    skip_host_keys = {"PATH", "HOME", "TMPDIR", "USER", "VIRTUAL_ENV"}
    for key, val in env.items():
        if key in skip_host_keys:
            continue
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend(["-e", "TMPDIR=/tmp", "-e", "HOME=/tmp"])

    cmd.append(spec.container_image)
    cmd.extend(inner_args)

    # 二次防线校验：严禁任何特权参数或 Docker Socket 暴露
    for token in cmd:
        lower = token.lower()
        if any(bad in lower for bad in _FORBIDDEN_CONTAINER_TOKENS):
            raise ValueError(f"检测到禁止的容器特权或 Socket 参数：{token}")
    return cmd


def stop_container_force(container_name: str) -> None:
    """在取消或超时时强制清理受限容器，防止僵尸容器残留。"""
    if not container_name:
        return
    try:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:  # noqa: BLE001
        pass
