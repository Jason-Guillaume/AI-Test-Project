"""阿里云云效 Codeup 只读 OpenAPI 客户端。

本模块严格区分「云效 Flow 流水线执行（已移除）」与「云效 Codeup 代码托管（只读查询）」：
- 仅调用 Codeup 官方只读接口查询仓库详情、分页分支列表与单分支最新提交 SHA。
- 使用独立保存的个人访问令牌（请求头 x-yunxiao-token），与 Jenkins MCP 凭据和
  Jenkins 拉代码凭据完全隔离。
- 所有异常和诊断信息均做令牌脱敏，不在错误文案或日志中暴露明文凭据。

未接入（属 Codeup 自身职责）：代码提交、合并请求、创建或删除分支均在 Codeup 完成。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx


class CodeupError(Exception):
    """Codeup 接口调用异常；消息已脱敏，不包含个人访问令牌。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        is_timeout: bool = False,
        is_auth_error: bool = False,
        is_repo_missing: bool = False,
        is_branch_missing: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_timeout = is_timeout
        self.is_auth_error = is_auth_error
        self.is_repo_missing = is_repo_missing
        self.is_branch_missing = is_branch_missing


@dataclass(frozen=True)
class CodeupRepositoryInfo:
    """Codeup 仓库只读元数据。"""

    repository_id: str
    name: str
    repository_url: str
    default_branch: str | None


@dataclass(frozen=True)
class CodeupBranchInfo:
    """Codeup 分支及其最近一次提交信息。"""

    name: str
    commit_sha: str
    commit_short_sha: str
    commit_title: str = ""
    committed_at: str | None = None
    default_branch: bool = False
    protected: bool = False


@dataclass(frozen=True)
class CodeupBranchPage:
    """Codeup 分支分页查询结果。"""

    items: list[CodeupBranchInfo]
    page: int
    per_page: int
    next_page: int | None
    total: int | None
    total_pages: int | None


def _parse_int_header(headers: httpx.Headers, key: str) -> int | None:
    """解析 Codeup 分页响应头中的正整数，空值或非法值返回 None。"""
    raw = (headers.get(key) or "").strip()
    if not raw or not raw.isdigit():
        return None
    value = int(raw)
    return value if value > 0 else None


def _parse_branch_item(item: dict[str, Any]) -> CodeupBranchInfo | None:
    """把 Codeup 分支对象归一化为内部数据结构。"""
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    commit = item.get("commit") if isinstance(item.get("commit"), dict) else {}
    commit_sha = str(commit.get("id") or item.get("commitId") or "").strip()
    short_sha = str(commit.get("shortId") or commit.get("short_id") or commit_sha[:8]).strip()
    title = str(commit.get("title") or commit.get("message") or "").splitlines()[0].strip()[:200] if (
        commit.get("title") or commit.get("message")
    ) else ""
    committed_at = str(commit.get("committedDate") or commit.get("authoredDate") or "").strip() or None
    return CodeupBranchInfo(
        name=name,
        commit_sha=commit_sha,
        commit_short_sha=short_sha,
        commit_title=title,
        committed_at=committed_at,
        default_branch=bool(item.get("defaultBranch") or item.get("default_branch")),
        protected=bool(item.get("protected")),
    )


class CodeupClient:
    """阿里云云效 Codeup 官方只读 API 客户端。"""

    def __init__(
        self,
        *,
        api_base_url: str,
        organization_id: str,
        repository_id: str,
        access_token: str,
        timeout_seconds: float = 12.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_base_url = api_base_url.rstrip("/")
        self.organization_id = organization_id.strip()
        self.repository_id = repository_id.strip()
        self._access_token = access_token.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
        )

    def close(self) -> None:
        """关闭内部持有的 HTTP 连接池。"""
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        """构建 Codeup OpenAPI 鉴权请求头（x-yunxiao-token）。"""
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-yunxiao-token": self._access_token,
        }

    def _scrub(self, text: str) -> str:
        """移除异常或返回文本中可能包含的访问令牌。"""
        cleaned = text
        if self._access_token:
            cleaned = cleaned.replace(self._access_token, "***")
        return cleaned[:400]

    def _repo_base_path(self) -> str:
        """拼接中心版 Codeup 仓库 API 基础路径，并对仓库标识做 URL 编码。"""
        org = quote(self.organization_id, safe="")
        repo = quote(self.repository_id, safe="")
        return f"{self.api_base_url}/oapi/v1/codeup/organizations/{org}/repositories/{repo}"

    def _get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        resource_kind: str = "repository",
    ) -> tuple[httpx.Response, Any]:
        """发送只读 GET 请求并将 401/403/404/超时转换为可操作的中文错误。"""
        try:
            response = self._client.get(url, params=params, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise CodeupError("连接云效 Codeup 超时，请检查网络或稍后重试", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise CodeupError(f"无法连接云效 Codeup：{type(exc).__name__}") from exc

        if response.status_code == 401:
            raise CodeupError(
                "Codeup 认证失败（401），请检查个人访问令牌是否有效或已过期",
                status_code=401,
                is_auth_error=True,
            )
        if response.status_code == 403:
            raise CodeupError(
                "Codeup 权限不足（403），请确认访问令牌具备该代码库的只读权限",
                status_code=403,
                is_auth_error=True,
            )
        if response.status_code == 404:
            if resource_kind == "branch":
                raise CodeupError(
                    "所选分支在 Codeup 中不存在或已被删除，请刷新分支列表后重新选择",
                    status_code=404,
                    is_branch_missing=True,
                )
            raise CodeupError(
                "Codeup 仓库不存在或当前令牌无权访问（404），请核对组织 ID 与仓库标识",
                status_code=404,
                is_repo_missing=True,
            )
        if response.status_code >= 400:
            raise CodeupError(
                f"Codeup 接口返回异常（HTTP {response.status_code}）",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise CodeupError("Codeup 接口返回非 JSON 响应，请确认 OpenAPI 地址是否正确") from exc
        return response, payload

    def get_repository(self) -> CodeupRepositoryInfo:
        """查询 Codeup 代码库详情，获取默认分支和克隆地址。"""
        _, payload = self._get(self._repo_base_path(), resource_kind="repository")
        if not isinstance(payload, dict):
            raise CodeupError("Codeup 仓库详情响应格式异常")
        data = payload.get("repository") if isinstance(payload.get("repository"), dict) else payload
        repo_id = str(data.get("id") or self.repository_id).strip()
        name = str(data.get("name") or data.get("pathWithNamespace") or repo_id).strip()
        repo_url = str(
            data.get("httpUrlToRepo")
            or data.get("http_url_to_repo")
            or data.get("webUrl")
            or data.get("web_url")
            or ""
        ).strip()
        default_branch = str(data.get("defaultBranch") or data.get("default_branch") or "").strip() or None
        return CodeupRepositoryInfo(
            repository_id=repo_id,
            name=name,
            repository_url=repo_url,
            default_branch=default_branch,
        )

    def list_branches(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        search: str | None = None,
        fetch_all: bool = False,
        max_pages: int = 10,
    ) -> CodeupBranchPage:
        """分页查询 Codeup 仓库真实分支；fetch_all=True 时按 x-next-page 自动翻页汇总。"""
        safe_page = max(1, page)
        safe_per_page = max(1, min(per_page, 100))
        url = f"{self._repo_base_path()}/branches"

        def _fetch_one(target_page: int) -> CodeupBranchPage:
            params: dict[str, Any] = {"page": target_page, "perPage": safe_per_page, "sort": "updated_desc"}
            if search and search.strip():
                params["search"] = search.strip()
            response, payload = self._get(url, params=params, resource_kind="repository")
            raw_list: list[Any]
            if isinstance(payload, list):
                raw_list = payload
            elif isinstance(payload, dict):
                raw_list = (
                    payload.get("branches")
                    or payload.get("items")
                    or payload.get("data")
                    or []
                )
                if not isinstance(raw_list, list):
                    raw_list = []
            else:
                raw_list = []

            items: list[CodeupBranchInfo] = []
            seen: set[str] = set()
            for raw in raw_list:
                if not isinstance(raw, dict):
                    continue
                parsed = _parse_branch_item(raw)
                if parsed and parsed.name not in seen:
                    seen.add(parsed.name)
                    items.append(parsed)

            next_page = _parse_int_header(response.headers, "x-next-page")
            total = _parse_int_header(response.headers, "x-total")
            total_pages = _parse_int_header(response.headers, "x-total-pages")
            # 某些网关未返回 x-next-page 但给了 x-total-pages 时，据此推断下一页。
            if next_page is None and total_pages is not None and target_page < total_pages:
                next_page = target_page + 1
            return CodeupBranchPage(
                items=items,
                page=target_page,
                per_page=safe_per_page,
                next_page=next_page,
                total=total,
                total_pages=total_pages,
            )

        first = _fetch_one(safe_page)
        if not fetch_all or first.next_page is None:
            return first

        # 自动翻页保护上限，防止超大仓库导致单次接口耗时失控。
        collected = list(first.items)
        seen_names = {item.name for item in collected}
        current = first
        fetched_pages = 1
        while current.next_page is not None and fetched_pages < max_pages:
            next_num = current.next_page
            if next_num <= current.page:
                break
            current = _fetch_one(next_num)
            fetched_pages += 1
            for item in current.items:
                if item.name not in seen_names:
                    seen_names.add(item.name)
                    collected.append(item)

        return CodeupBranchPage(
            items=collected,
            page=safe_page,
            per_page=safe_per_page,
            next_page=current.next_page,
            total=first.total or len(collected),
            total_pages=first.total_pages,
        )

    def get_branch(self, branch_name: str) -> CodeupBranchInfo:
        """查询单个分支的最新提交 SHA；分支被删除或不存在时抛出 is_branch_missing=True。"""
        normalized = branch_name.strip()
        if not normalized:
            raise CodeupError("分支名称不能为空", is_branch_missing=True)
        # 含斜杠的分支名（如 feature/login）必须编码斜杠，否则路径会被拆段。
        encoded_branch = quote(normalized, safe="")
        url = f"{self._repo_base_path()}/branches/{encoded_branch}"
        _, payload = self._get(url, resource_kind="branch")
        if not isinstance(payload, dict):
            raise CodeupError("Codeup 分支详情响应格式异常")
        data = payload.get("branch") if isinstance(payload.get("branch"), dict) else payload
        parsed = _parse_branch_item(data)
        if parsed is None:
            raise CodeupError(
                f"所选分支 {normalized} 在 Codeup 中不存在或已被删除",
                status_code=404,
                is_branch_missing=True,
            )
        return parsed
