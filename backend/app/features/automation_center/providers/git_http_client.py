"""通用 Git HTTP/HTTPS 只读客户端（支持用户名 + 密码认证）。

通过系统 ``git ls-remote`` 直接查询远端仓库默认分支、真实分支列表与最新提交 SHA，
不依赖云效组织 ID、仓库数字 ID 或个人访问令牌，兼容 Codeup / GitLab / GitHub / 内网 Git。

安全约束：
- 凭据仅通过子进程环境变量（``GIT_CONFIG_COUNT`` + ``http.extraHeader``）传递，
  绝不拼接进命令行参数、仓库 URL、磁盘文件或错误日志。
- 固定设置 ``GIT_TERMINAL_PROMPT=0``，防止凭据异常时进程阻塞等待交互输入。
- 当前阶段仅提供只读分支与提交查询；后续拉取代码与脚本修改可复用同一套认证环境变量构造逻辑。
"""

from __future__ import annotations

import base64
import math
import os
import re
import subprocess
from urllib.parse import urlsplit

from app.features.automation_center.providers.codeup_client import (
    CodeupBranchInfo,
    CodeupBranchPage,
    CodeupError,
    CodeupRepositoryInfo,
)

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_AUTH_HEADER_RE = re.compile(r"(?i)authorization\s*[:=]\s*\S+(?:\s+\S+)?")


def build_git_http_env(username: str | None = None, password: str | None = None) -> dict[str, str]:
    """构造无交互、凭据不落盘的 Git 子进程环境变量。

    当提供用户名与密码时，通过 Git 2.31+ 原生 ``GIT_CONFIG_*`` 环境变量注入 Basic 认证头，
    避免密钥出现在进程命令行或 URL 中。
    """
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/true",
    }
    clean_user = (username or "").strip()
    clean_pass = password or ""
    if clean_user and clean_pass:
        # 使用 RFC 7617 Basic 编码并通过环境变量注入请求头，避免暴露在 argv。
        encoded = base64.b64encode(f"{clean_user}:{clean_pass}".encode("utf-8")).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {encoded}"
    return env


def _parse_ls_remote_output(stdout: str) -> tuple[str | None, list[CodeupBranchInfo]]:
    """解析 ``git ls-remote --symref`` 输出，提取远端默认分支与全部分支列表。"""
    remote_default: str | None = None
    branches_raw: list[tuple[str, str]] = []
    seen: set[str] = set()

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("ref: "):
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip() == "HEAD":
                target_ref = parts[0][5:].strip()
                if target_ref.startswith("refs/heads/"):
                    remote_default = target_ref[len("refs/heads/"):].strip() or None
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        sha, ref_name = parts[0].strip(), parts[1].strip()
        if not _HEX_SHA_RE.fullmatch(sha):
            continue
        if not ref_name.startswith("refs/heads/"):
            continue
        branch_name = ref_name[len("refs/heads/"):].strip()
        if not branch_name or branch_name in seen:
            continue
        seen.add(branch_name)
        branches_raw.append((branch_name, sha.lower()))

    items = [
        CodeupBranchInfo(
            name=name,
            commit_sha=sha,
            commit_short_sha=sha[:8],
            commit_title="",
            committed_at=None,
            default_branch=bool(remote_default and name == remote_default),
            protected=False,
        )
        for name, sha in branches_raw
    ]
    # 默认分支排在最前，其余分支按名称排序，保证前端展示稳定。
    items.sort(key=lambda item: (0 if item.default_branch else 1, item.name.lower()))
    return remote_default, items


class GitHttpClient:
    """基于标准 Git HTTP/HTTPS 协议的只读仓库客户端。"""

    def __init__(
        self,
        *,
        repository_url: str,
        username: str = "",
        password: str = "",
        timeout_seconds: float = 15.0,
    ) -> None:
        self.repository_url = repository_url.strip()
        self.username = username.strip()
        self._password = password
        self.timeout_seconds = timeout_seconds
        self._cached_snapshot: tuple[str | None, list[CodeupBranchInfo]] | None = None

    def close(self) -> None:
        """与 CodeupClient 对齐的资源释放接口（当前无长连接需要关闭）。"""
        self._cached_snapshot = None

    def _scrub(self, text: str) -> str:
        """脱敏 Git 错误输出，清除明文密码、Basic 编码串和认证头。"""
        cleaned = (text or "").replace("\x00", "")
        if self._password:
            cleaned = cleaned.replace(self._password, "***")
            if self.username:
                encoded = base64.b64encode(
                    f"{self.username}:{self._password}".encode("utf-8"),
                ).decode("ascii")
                cleaned = cleaned.replace(encoded, "***")
        cleaned = _AUTH_HEADER_RE.sub("Authorization: ***", cleaned)
        return cleaned.strip()[:400]

    def _run_ls_remote(self, refs: tuple[str, ...]) -> str:
        """执行单次 ``git ls-remote`` 命令并把进程异常归一化为 CodeupError。"""
        cmd = ["git", "ls-remote", "--symref", "--", self.repository_url, *refs]
        env = build_git_http_env(self.username, self._password)
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CodeupError(
                "连接远端 Git 仓库超时，请检查网络或仓库地址",
                is_timeout=True,
            ) from exc
        except FileNotFoundError as exc:
            raise CodeupError("服务端未安装 git 命令，无法通过 Git HTTP 协议访问仓库") from exc
        except OSError as exc:
            raise CodeupError(f"执行 Git 命令失败：{type(exc).__name__}") from exc

        if proc.returncode != 0:
            raw_err = self._scrub(proc.stderr or proc.stdout)
            lower = raw_err.lower()
            if any(token in lower for token in ("authentication failed", "invalid username or password", "could not read username", "401")):
                raise CodeupError(
                    "Git 认证失败（401），请检查用户名或密码是否正确",
                    status_code=401,
                    is_auth_error=True,
                )
            if any(token in lower for token in ("403", "permission denied", "access denied", "forbidden")):
                raise CodeupError(
                    "Git 权限不足（403），当前账号无权访问该仓库",
                    status_code=403,
                    is_auth_error=True,
                )
            if any(token in lower for token in ("repository not found", "not found", "404", "does not appear to be a git repository")):
                raise CodeupError(
                    "远端 Git 仓库不存在或当前账号无权访问（404），请核对仓库地址",
                    status_code=404,
                    is_repo_missing=True,
                )
            if any(token in lower for token in ("could not resolve host", "failed to connect", "connection refused", "timed out")):
                raise CodeupError(f"无法连接远端 Git 仓库：{raw_err.splitlines()[0] if raw_err else '网络不可达'}")
            first_line = raw_err.splitlines()[0] if raw_err else f"退出码 {proc.returncode}"
            raise CodeupError(f"访问远端 Git 仓库失败：{first_line}")
        return proc.stdout

    def _load_snapshot(self) -> tuple[str | None, list[CodeupBranchInfo]]:
        """在单次会话内缓存 HEAD 与全部分支快照，避免测试连接重复执行两次 ls-remote。"""
        if self._cached_snapshot is None:
            stdout = self._run_ls_remote(("HEAD", "refs/heads/*"))
            self._cached_snapshot = _parse_ls_remote_output(stdout)
        return self._cached_snapshot

    def get_repository(self) -> CodeupRepositoryInfo:
        """读取远端仓库基础信息与默认分支。"""
        remote_default, _ = self._load_snapshot()
        parsed_path = urlsplit(self.repository_url).path.strip("/")
        repo_name = parsed_path.split("/")[-1] if parsed_path else self.repository_url
        if repo_name.endswith(".git"):
            repo_name = repo_name[:-4]
        return CodeupRepositoryInfo(
            repository_id="",
            name=repo_name or self.repository_url,
            repository_url=self.repository_url,
            default_branch=remote_default,
        )

    def list_branches(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        search: str | None = None,
        fetch_all: bool = False,
    ) -> CodeupBranchPage:
        """查询远端 Git 仓库真实分支列表，支持关键词筛选与内存分页。"""
        _, all_items = self._load_snapshot()
        keyword = (search or "").strip().lower()
        filtered = [item for item in all_items if keyword in item.name.lower()] if keyword else list(all_items)
        total = len(filtered)
        safe_page = max(1, page)
        safe_per_page = max(1, min(per_page, 100))

        if fetch_all:
            return CodeupBranchPage(
                items=filtered,
                page=1,
                per_page=max(1, total) if total else safe_per_page,
                next_page=None,
                total=total,
                total_pages=1 if total else 0,
            )

        total_pages = math.ceil(total / safe_per_page) if total else 0
        start = (safe_page - 1) * safe_per_page
        page_items = filtered[start:start + safe_per_page]
        next_page = safe_page + 1 if safe_page < total_pages else None
        return CodeupBranchPage(
            items=page_items,
            page=safe_page,
            per_page=safe_per_page,
            next_page=next_page,
            total=total,
            total_pages=total_pages,
        )

    def get_branch(self, branch_name: str) -> CodeupBranchInfo:
        """精确查询单个分支的最新提交 SHA；分支不存在时抛出 is_branch_missing=True。"""
        normalized = branch_name.strip()
        if not normalized:
            raise CodeupError("分支名称不能为空", is_branch_missing=True)
        stdout = self._run_ls_remote((f"refs/heads/{normalized}",))
        _, items = _parse_ls_remote_output(stdout)
        for item in items:
            if item.name == normalized:
                return item
        raise CodeupError(
            f"所选分支 {normalized} 在远端 Git 仓库中不存在或已被删除，请刷新分支列表后重新选择",
            status_code=404,
            is_branch_missing=True,
        )
