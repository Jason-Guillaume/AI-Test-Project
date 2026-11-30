"""本机脚本执行器。读取操作者预先配置的 POSIX 工作区，不管理 Git 检出或 AI 写入。"""

from __future__ import annotations

import hashlib
import os
import selectors
import signal
import subprocess
import time
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter, ValidationError

from app.core.config import settings
from app.core.http.errors import bad_request, not_found
from app.core.models.identity import User
from app.features.automation_center.schemas import LocalExecutionSnapshot

LOG_LIMIT = 200_000
_Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]
_Script = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class LocalProfileOption(BaseModel):
    """页面可选择的执行配置，只公开名称、脚本相对路径和环境。"""

    name: _Name
    scripts: list[_Script] = Field(min_length=1, max_length=200)
    environments: list[_Name] = Field(default_factory=list, max_length=30)


class LocalProfile(LocalProfileOption):
    """由工作站操作者维护的进程配置，命令和绝对路径仅供本机后端读取。"""

    user_id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    working_directory: str
    argv: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(min_length=1, max_length=40)
    timeout_seconds: int = Field(60, ge=1, le=300)


class LocalVersion(BaseModel):
    """直接从工作区读取的分支、提交和变更状态。"""

    branch: str
    commit_sha: str
    worktree_dirty: bool


def profiles(project_id: int, actor: User, peer: str) -> dict[str, LocalProfile]:
    """只允许本机开发进程中明确配置的账号操作相应项目下的脚本。"""
    if (
        os.name != "posix"
        or settings.APP_ENV.strip().lower() != "development"
        or not settings.AUTOMATION_LOCAL_PROFILES_FILE
        or peer not in {"127.0.0.1", "::1"}
    ):
        return {}
    try:
        configs = TypeAdapter(list[LocalProfile]).validate_json(
            Path(settings.AUTOMATION_LOCAL_PROFILES_FILE).read_bytes()
        )
    except (OSError, ValidationError) as exc:
        raise bad_request("本机执行配置文件无法读取或格式不正确") from exc
    selected = [item for item in configs if item.project_id == project_id and item.user_id == actor.id]
    if len({item.name for item in selected}) != len(selected):
        raise bad_request("本机执行配置名称重复")
    return {item.name: item for item in selected}


def get_profile(project_id: int, actor: User, peer: str, name: str) -> LocalProfile:
    """未知配置和未经本机授权的配置统一隐藏。"""
    profile = profiles(project_id, actor, peer).get(name)
    if profile is None:
        raise not_found("本机执行配置不存在")
    return profile


def working_directory(profile: LocalProfile) -> Path:
    """要求工作站配置使用绝对目录，避免读取进程启动目录中的同名文件。"""
    path = Path(profile.working_directory)
    if not path.is_absolute() or not path.is_dir():
        raise bad_request("本机执行配置的工作目录不存在或并非绝对路径")
    return path.resolve()


def _process_env() -> dict[str, str]:
    """只继承运行时必需变量，平台数据库、令牌和代理配置不传给脚本。"""
    return {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR") if key in os.environ}


def _git(root: Path, *args: str) -> bytes:
    """在配置目录内执行只读 Git 查询，禁用索引写入与外部 FSMonitor。"""
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
        env={**_process_env(), "GIT_OPTIONAL_LOCKS": "0"},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=5,
    ).stdout


def inspect_worktree(root: Path) -> tuple[LocalVersion, bytes]:
    """获取运行前可追溯的 Git 状态，包含未跟踪文件和 detached HEAD。"""
    try:
        head = _git(root, "rev-parse", "--verify", "HEAD").decode().strip()
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").decode(errors="replace").strip()
        status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    except (OSError, subprocess.SubprocessError) as exc:
        raise bad_request("无法读取本机 Git 状态，请确认目录属于已提交过的 Git 工作区") from exc
    return LocalVersion(branch="" if branch == "HEAD" else branch, commit_sha=head, worktree_dirty=bool(status)), status


def prepare_script(
    profile: LocalProfile, root: Path, script: str, status: bytes,
) -> tuple[str, LocalExecutionSnapshot]:
    """复核脚本仍在允许目录内，保存原始内容 SHA-256 与有界的工作区状态。"""
    path = Path(script)
    if script not in profile.scripts or path.is_absolute() or ".." in path.parts:
        raise bad_request("请选择本机配置中允许的相对脚本路径")
    try:
        resolved = (root / path).resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError
        with resolved.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except (OSError, RuntimeError, ValueError) as exc:
        raise bad_request("本机脚本不存在或超出配置的工作目录") from exc
    entries = status.decode(errors="replace").split("\0")[:-1]
    shown = [entry[:500] for entry in entries[:50]]
    return f"./{resolved.relative_to(root)}", LocalExecutionSnapshot(
        profile=profile.name, script=script, script_sha256=digest, worktree_dirty=bool(status),
        worktree_status=shown, worktree_status_sha256=hashlib.sha256(status).hexdigest(),
        worktree_status_truncated=len(entries) > 50 or shown != entries[:50],
    )


def execute(profile: LocalProfile, root: Path, script_arg: str, environment: str) -> tuple[int | None, str, bool, bool]:
    """运行结构化参数并收集有界日志；超时终止整个进程组，返回进程实际退出码。"""
    deadline = time.monotonic() + profile.timeout_seconds
    tail = bytearray()
    truncated = timed_out = False
    with subprocess.Popen(
        [*profile.argv, script_arg], cwd=root, env={**_process_env(), "TEST_ENVIRONMENT": environment},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process, selectors.DefaultSelector() as selector:
        assert process.stdout is not None
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            # 始终只保留日志尾部，长输出不会占满内存或磁盘。
            while selector.select(max(0, deadline - time.monotonic())):
                chunk = process.stdout.read1(65536)
                if not chunk or time.monotonic() >= deadline:
                    break
                tail.extend(chunk)
                if len(tail) > LOG_LIMIT:
                    truncated = True
                    del tail[:-LOG_LIMIT]
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(process.args, profile.timeout_seconds)
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # 进程退出后也清理同组的遗留子进程，防止试跑持续占用端口。
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    return process.returncode, tail.decode(errors="replace"), truncated, timed_out
