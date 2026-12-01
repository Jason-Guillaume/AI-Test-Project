"""通用 Git HTTP/HTTPS 只读客户端（纯 Python httpx 实现 Git Smart HTTP，无需系统 git 命令）。

通过标准 Git Smart HTTP 协议（``GET <repo_url>/info/refs?service=git-upload-pack``）
查询远端仓库默认分支（``symref=HEAD:refs/heads/...``）、真实分支列表与最新提交 SHA：
- 零外部命令依赖：即使后端运行在未安装 ``git`` CLI 的精简容器中也可正常工作。
- 兼容 Codeup / GitLab / GitHub / Gitea / 内网 Git，无需组织 ID、仓库数字 ID 或个人访问令牌。
- 凭据仅通过 HTTP ``Authorization: Basic`` 请求头发送，绝不拼入 URL、磁盘文件或错误日志。
- 同时保留 ``build_git_http_env`` 供后续平台拉取代码与修改脚本的子进程复用。
"""

from __future__ import annotations

import base64
import math
import os
import re
from urllib.parse import urlsplit

import httpx

from app.features.automation_center.providers.codeup_client import (
    CodeupBranchInfo,
    CodeupBranchPage,
    CodeupError,
    CodeupRepositoryInfo,
)

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_AUTH_HEADER_RE = re.compile(r"(?i)authorization\s*[:=]\s*\S+(?:\s+\S+)?")
_MAX_INFO_REFS_BYTES = 8 * 1024 * 1024


def build_git_http_env(username: str | None = None, password: str | None = None) -> dict[str, str]:
    """构造无交互、凭据不落盘的 Git 子进程环境变量（供后续 clone/push 流程复用）。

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


def _iter_pkt_lines(data: bytes) -> list[bytes]:
    """解析 Git Smart HTTP pkt-line 字节流，返回每条有效负载（跳过 0000/0001/0002 控制包）。"""
    packets: list[bytes] = []
    pos = 0
    total = len(data)
    while pos + 4 <= total:
        length_hex = data[pos:pos + 4]
        try:
            pkt_len = int(length_hex.decode("ascii"), 16)
        except (UnicodeDecodeError, ValueError):
            break
        if pkt_len in (0, 1, 2):
            pos += 4
            continue
        if pkt_len < 4 or pos + pkt_len > total:
            break
        packets.append(data[pos + 4:pos + pkt_len])
        pos += pkt_len
    return packets


def _parse_smart_http_refs(data: bytes) -> tuple[str | None, list[CodeupBranchInfo]]:
    """解析 Git Smart HTTP ``info/refs?service=git-upload-pack`` 响应（兼容哑 HTTP 文本格式）。"""
    remote_default: str | None = None
    head_sha: str | None = None
    branches_raw: list[tuple[str, str]] = []
    seen: set[str] = set()

    packets = _iter_pkt_lines(data)
    if packets:
        lines = [pkt.decode("utf-8", errors="replace").rstrip("\r\n") for pkt in packets]
    else:
        # 兼容部分仅实现 Dumb HTTP（纯 <sha>\t<ref> 行）的静态 Git 服务端。
        lines = data.decode("utf-8", errors="replace").splitlines()

    for line in lines:
        if not line or line.startswith("#"):
            continue
        # 首条 ref 携带以 NUL 分隔的能力列表，例如 "symref=HEAD:refs/heads/master"。
        ref_part, sep, cap_part = line.partition("\x00")
        if sep and cap_part:
            for cap in cap_part.split():
                if cap.startswith("symref=HEAD:refs/heads/"):
                    remote_default = cap[len("symref=HEAD:refs/heads/"):].strip() or None
        parts = ref_part.strip().split(None, 1)
        if len(parts) != 2:
            continue
        sha, ref_name = parts[0].strip(), parts[1].strip()
        if not _HEX_SHA_RE.fullmatch(sha):
            continue
        if ref_name == "HEAD":
            head_sha = sha.lower()
            continue
        if not ref_name.startswith("refs/heads/"):
            continue
        branch_name = ref_name[len("refs/heads/"):].strip()
        if not branch_name or branch_name in seen:
            continue
        seen.add(branch_name)
        branches_raw.append((branch_name, sha.lower()))

    # 若服务端未通过 symref 声明默认分支，仅当 HEAD SHA 唯一命中单个分支时推断为默认分支。
    if not remote_default and head_sha:
        matched = [name for name, sha in branches_raw if sha == head_sha]
        if len(matched) == 1:
            remote_default = matched[0]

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


def _parse_ls_remote_output(stdout: str) -> tuple[str | None, list[CodeupBranchInfo]]:
    """解析 ``git ls-remote --symref`` 文本输出，保留兼容辅助方法。"""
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
        if not _HEX_SHA_RE.fullmatch(sha) or not ref_name.startswith("refs/heads/"):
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
    items.sort(key=lambda item: (0 if item.default_branch else 1, item.name.lower()))
    return remote_default, items


class GitHttpClient:
    """基于标准 Git Smart HTTP 协议的纯 Python 只读仓库客户端。"""

    def __init__(
        self,
        *,
        repository_url: str,
        username: str = "",
        password: str = "",
        timeout_seconds: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.repository_url = repository_url.strip().rstrip("/")
        self.username = username.strip()
        self._password = password
        self.timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=True,
        )
        self._cached_snapshot: tuple[str | None, list[CodeupBranchInfo]] | None = None

    def close(self) -> None:
        """释放底层 HTTP 连接池与会话快照缓存。"""
        self._cached_snapshot = None
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        """构造 Git Smart HTTP 探测请求头；私有仓库附加 RFC 7617 Basic 凭据。"""
        headers = {
            "Accept": "application/x-git-upload-pack-advertisement, text/plain, */*",
            "User-Agent": "git/2.45.0",
        }
        if self.username and self._password:
            encoded = base64.b64encode(
                f"{self.username}:{self._password}".encode("utf-8"),
            ).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        return headers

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

    def _fetch_info_refs(self) -> bytes:
        """请求远端 ``/info/refs?service=git-upload-pack``；若地址未带 ``.git`` 且 404，自动补 ``.git`` 重试一次。"""
        candidate_urls = [f"{self.repository_url}/info/refs"]
        if not self.repository_url.endswith(".git"):
            candidate_urls.append(f"{self.repository_url}.git/info/refs")

        headers = self._headers()
        response: httpx.Response | None = None
        for idx, target_url in enumerate(candidate_urls):
            try:
                response = self._client.get(
                    target_url,
                    params={"service": "git-upload-pack"},
                    headers=headers,
                )
            except httpx.TimeoutException as exc:
                raise CodeupError(
                    "连接远端 Git 仓库超时，请检查网络或仓库地址",
                    is_timeout=True,
                ) from exc
            except httpx.HTTPError as exc:
                raise CodeupError(
                    f"无法连接远端 Git 仓库：{self._scrub(type(exc).__name__)}",
                ) from exc

            if response.status_code == 404 and idx + 1 < len(candidate_urls):
                continue
            break

        assert response is not None
        if response.status_code == 401:
            raise CodeupError(
                "Git 认证失败（401），请检查用户名或密码是否正确",
                status_code=401,
                is_auth_error=True,
            )
        if response.status_code == 403:
            raise CodeupError(
                "Git 权限不足（403），当前账号无权访问该仓库",
                status_code=403,
                is_auth_error=True,
            )
        if response.status_code == 404:
            raise CodeupError(
                "远端 Git 仓库不存在或当前账号无权访问（404），请核对仓库地址",
                status_code=404,
                is_repo_missing=True,
            )
        if response.status_code >= 400:
            raise CodeupError(
                f"访问远端 Git 仓库失败（HTTP {response.status_code}）",
                status_code=response.status_code,
            )
        content_type = response.headers.get("content-type", "").lower()
        if "text/html" in content_type:
            # 部分代码托管平台在未登录时会返回 200 登录页 HTML，需明确识别为认证失败或地址有误。
            raise CodeupError(
                "远端返回了网页内容而非 Git 协议响应，请核对仓库地址（建议以 .git 结尾）与用户名密码",
                status_code=401,
                is_auth_error=True,
            )
        if len(response.content) > _MAX_INFO_REFS_BYTES:
            raise CodeupError("远端 Git 仓库分支清单响应超过 8 MB 限制")
        return response.content

    def _load_snapshot(self) -> tuple[str | None, list[CodeupBranchInfo]]:
        """在单次会话内缓存 HEAD 与全部分支快照，避免测试连接重复请求两次。"""
        if self._cached_snapshot is None:
            raw = self._fetch_info_refs()
            self._cached_snapshot = _parse_smart_http_refs(raw)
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
        """查询远端 Git 仓库真实分支列表，支持关键词筛选与分页。"""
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
        _, all_items = self._load_snapshot()
        for item in all_items:
            if item.name == normalized:
                return item
        raise CodeupError(
            f"所选分支 {normalized} 在远端 Git 仓库中不存在或已被删除，请刷新分支列表后重新选择",
            status_code=404,
            is_branch_missing=True,
        )
