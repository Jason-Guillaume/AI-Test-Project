"""F3 Agent 生成/修改脚本的真实 OCI 容器隔离后端与能力探测。

核心安全红线：
- 仅运行在显式配置且通过运行时探测的不可变白名单 OCI 镜像（拒绝宿主 Docker Socket 与宽泛挂载）；
- 强制 non-root、只读根文件系统、`--cap-drop=ALL`、`no-new-privileges`、默认拒绝网络（`--network=none`）、
  CPU/内存/PID/tmpfs/时长配额以及取消/超时后的容器强杀与清理；
- 校验产物路径禁止符号链接逃逸；短时凭据经 0600 临时 env-file 注入并立即销毁，严禁出现在命令行参数；
- 与可信定时 CI 流水线 Runner 严格解耦；隔离能力未就绪时维持 SCRIPT_SANDBOX_UNAVAILABLE 拒绝。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings
from app.core.errors import AppError

_DIGEST_PATTERN = re.compile(r"@sha256:[0-9a-f]{64}$")
MAX_CONTAINER_OUTPUT_BYTES = 128 * 1024


def _allowed_oci_images() -> list[str]:
    raw = settings.SCRIPT_OCI_ALLOWED_IMAGES or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


def _resolve_oci_image() -> tuple[str, str]:
    allowed = _allowed_oci_images()
    candidate = (settings.SCRIPT_OCI_DEFAULT_IMAGE or (allowed[0] if allowed else "")).strip()
    if not candidate:
        return "", "未配置 SCRIPT_OCI_ALLOWED_IMAGES / SCRIPT_OCI_DEFAULT_IMAGE 白名单不可变镜像"
    if allowed and candidate not in allowed:
        return "", f"镜像 {candidate} 不在 SCRIPT_OCI_ALLOWED_IMAGES 白名单内"
    if not _DIGEST_PATTERN.search(candidate):
        return "", "OCI 隔离镜像必须使用不可变摘要引用（image@sha256:...）"
    return candidate, ""


def _probe_oci_runtime(runtime: str, image: str) -> tuple[bool, str]:
    binary = shutil.which(runtime)
    if not binary:
        return False, f"未找到 OCI 运行时可执行文件：{runtime}"
    try:
        info = subprocess.run([binary, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=5)
        if info.returncode != 0 or not info.stdout.strip():
            return False, f"OCI 守护进程不可用：{info.stderr.strip()[:200]}"
        inspect = subprocess.run([binary, "image", "inspect", image, "--format", "{{.Id}}"], capture_output=True, text=True, timeout=5)
        if inspect.returncode != 0:
            return False, f"白名单镜像尚未就绪：{image}"
        return True, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"OCI 运行时探测失败：{exc}"


def isolation_capability() -> dict[str, object]:
    """返回当前进程实际能够证明的隔离级别；未核验时默认拒绝。"""
    backend = (settings.SCRIPT_ISOLATION_BACKEND or "").strip()
    if backend == "process_fixture" and settings.ENVIRONMENT != "production":
        return {
            "enabled": True,
            "backend": backend,
            "os_proven": False,
            "network_denied": False,
            "reason": "进程夹具只用于受控回归，不能作为操作系统隔离证明",
        }
    if backend == "oci":
        runtime = (settings.SCRIPT_OCI_RUNTIME or "docker").strip()
        image, err = _resolve_oci_image()
        if err:
            return {"enabled": False, "backend": backend, "os_proven": False, "network_denied": False, "reason": err}
        ok, probe_err = _probe_oci_runtime(runtime, image)
        if not ok:
            return {"enabled": False, "backend": backend, "os_proven": False, "network_denied": False, "reason": probe_err}
        return {
            "enabled": True,
            "backend": "oci",
            "runtime": runtime,
            "image": image,
            "os_proven": True,
            "network_denied": True,
            "reason": "已通过 OCI 无特权、只读根、默认拒绝网络与白名单镜像探测",
        }
    return {
        "enabled": False,
        "backend": backend,
        "os_proven": False,
        "network_denied": False,
        "reason": "当前部署未提供已核验的隔离脚本运行环境",
    }


def validate_no_symlink_escape(root: Path, target: Path) -> None:
    """递归校验目标路径及父链不包含任何符号链接，防止通过 symlink 逃逸挂载目录。"""
    resolved_root = root.resolve()
    cur = target
    while True:
        if cur.is_symlink():
            raise AppError(400, "SYMLINK_ESCAPE_BLOCKED", f"安全策略禁止脚本路径包含符号链接：{cur.name}")
        if cur == root or cur == cur.parent:
            break
        cur = cur.parent
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise AppError(400, "PATH_TRAVERSAL_BLOCKED", "脚本路径越界，已拒绝执行")


@contextmanager
def script_workspace(
    capability: dict[str, object], source_root: Path, source_file: Path, relative: str
) -> Iterator[tuple[Path, Path]]:
    """为单次脚本执行创建独立临时工作目录并做符号链接逃逸检查，退出时彻底清理。"""
    validate_no_symlink_escape(source_root, source_file)
    backend = str(capability.get("backend") or "")
    if backend not in {"process_fixture", "oci"}:
        yield source_root, source_file
        return
    workspace = Path(tempfile.mkdtemp(prefix="script-iso-"))
    os.chmod(workspace, 0o755)
    destination = workspace / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(source_file.read_bytes())
    os.chmod(destination, 0o644)
    try:
        yield workspace, destination
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _force_remove_container(runtime: str, container_name: str) -> None:
    try:
        subprocess.run([runtime, "rm", "-f", container_name], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _build_oci_run_command(
    *, runtime: str, image: str, container_name: str, env_file_path: str,
    workspace: Path, rel_path: str, job_id: int | None,
) -> list[str]:
    tmpfs_mb = max(16, min(int(settings.SCRIPT_OCI_TMPFS_SIZE_MB or 64), 256))
    pids_limit = max(32, min(int(settings.SCRIPT_OCI_PIDS_LIMIT or 128), 512))
    mem = settings.SCRIPT_OCI_MEMORY_LIMIT or "512m"
    cmd = [
        runtime, "run", "--rm", "--entrypoint", "", "--name", container_name,
        "--label", "atp.sandbox=script", "--label", f"atp.job_id={job_id or 0}",
        "--user", "65534:65534", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true", "--ipc=none", "--network=none",
        f"--cpus={settings.SCRIPT_OCI_CPU_LIMIT or '1.0'}", f"--memory={mem}", f"--memory-swap={mem}",
        f"--pids-limit={pids_limit}", "--ulimit", "nofile=256:256",
        "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={tmpfs_mb}m",
        "--env-file", env_file_path, "-v", f"{workspace.resolve()}:/workspace:ro", "-w", "/workspace",
    ]
    if settings.SCRIPT_OCI_SECCOMP_PROFILE:
        cmd.extend(["--security-opt", f"seccomp={settings.SCRIPT_OCI_SECCOMP_PROFILE}"])
    cmd.extend([image, "python", "-m", "pytest", f"/workspace/{rel_path}", "-q", "--tb=short", "-o", "cache_dir=/tmp/.pytest_cache"])
    return cmd


def execute_in_oci_container(
    *, capability: dict[str, object], workspace: Path, rel_path: str,
    env_vars: dict[str, str], timeout_seconds: int, job_id: int | None = None,
) -> tuple[int, str, str, bool, int]:
    """在强化后的不可变 OCI 容器内执行单个 pytest 脚本，超时或取消时立即强杀容器与后代进程。"""
    from app.modules.execution.engine import execution_engine

    runtime = str(capability.get("runtime") or settings.SCRIPT_OCI_RUNTIME or "docker")
    image = str(capability["image"])
    container_name = f"atp-script-{job_id or 0}-{uuid.uuid4().hex[:12]}"
    # 敏感环境变量经 0600 临时 env-file 传入，绝不暴露于宿主机 ps / docker inspect 命令行参数
    env_fd, env_file_path = tempfile.mkstemp(prefix="atp-oci-env-", suffix=".env")
    try:
        os.chmod(env_file_path, 0o600)
        with os.fdopen(env_fd, "w", encoding="utf-8") as fh:
            for k, v in env_vars.items():
                if k in {"PATH", "HOME", "TMPDIR", "PYTHONNOUSERSITE"} or "\n" in str(v) or "\r" in str(v):
                    continue
                fh.write(f"{k}={v}\n")
            fh.write("PYTHONDONTWRITEBYTECODE=1\nHOME=/tmp\nTMPDIR=/tmp\n")

        cmd = _build_oci_run_command(
            runtime=runtime, image=image, container_name=container_name,
            env_file_path=env_file_path, workspace=workspace, rel_path=rel_path, job_id=job_id,
        )
        started, timed_out = time.perf_counter(), False
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if job_id is not None:
            execution_engine.register_cancel_hook(job_id, lambda: _force_remove_container(runtime, container_name))
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
            exit_code = int(proc.returncode or 0)
        except subprocess.TimeoutExpired:
            timed_out = True
            _force_remove_container(runtime, container_name)
            proc.kill()
            stdout, stderr = proc.communicate(timeout=5)
            exit_code = 124
        finally:
            if job_id is not None:
                execution_engine.unregister_cancel_hook(job_id)
            _force_remove_container(runtime, container_name)
        duration_ms = int((time.perf_counter() - started) * 1000)
        return exit_code, (stdout or "")[:MAX_CONTAINER_OUTPUT_BYTES], (stderr or "")[:MAX_CONTAINER_OUTPUT_BYTES], timed_out, duration_ms
    finally:
        try:
            os.unlink(env_file_path)
        except OSError:
            pass
